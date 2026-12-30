import type { QueryClient } from '@tanstack/react-query';
import { API_BASE_PATH, getAccessToken } from '@/lib/api';
import {
  getPendingUploads,
  markUploading,
  markRetryable,
  markTerminal,
  markPendingForRetry,
  getStoragePersisted,
  purgeAbandoned,
  dismiss as dismissRecord,
  queuedUnits,
  settleUploads,
  type QueuedUpload,
} from '@/lib/upload-queue';
import {
  bulkUploadLimitFromBody,
  mergeBulkUploadResponses,
  type BulkUploadErrorCode,
  type BulkUploadResponse,
} from '@/lib/hooks/use-items';
import { invalidateItemListCaches } from '@/lib/hooks/cache-invalidation';
import { fetchBulkUploadLimit } from '@/lib/hooks/use-features';
import { packUnits } from '@/lib/upload-units';

// A flat file-count chunk (previously 20) doesn't account for file size: 20
// modern phone photos routinely exceed nginx's default 50MB
// client_max_body_size, producing a 413 that isn't recognized as the known
// BULK_LIMIT_EXCEEDED case (which only the backend's own count-based 400
// carries), so the whole chunk lands in retry backoff. Chunking by a
// byte budget well under that cap avoids the 413 in the common case and
// shrinks the retry/close-window blast radius regardless.
const BULK_UPLOAD_CHUNK_SIZE = 8;
const BULK_UPLOAD_MAX_BYTES = 15 * 1024 * 1024;
const MAX_ATTEMPTS = 5;
const RETRY_BACKOFF_BASE_MS = 5000;

class BulkLimitExceededError extends Error {
  constructor(public readonly limit: number) {
    super(`Server bulk upload limit is ${limit}`);
  }
}

class PayloadTooLargeError extends Error {
  constructor() {
    super('Bulk upload request failed with status 413');
  }
}

// Codes for files the server will reject again however often they are resent,
// so offering a retry for them would only repeat the failure.
const PERMANENT_ERROR_CODES: ReadonlySet<BulkUploadErrorCode> = new Set<BulkUploadErrorCode>([
  'too_large',
  'group_too_large',
  'unsupported_format',
  'duplicate',
  'main_photo_duplicate',
  'invalid_image',
]);

function isRetryable(errorCode: BulkUploadErrorCode | null): boolean {
  return errorCode === null || !PERMANENT_ERROR_CODES.has(errorCode);
}

// The server's max_bulk_upload_count (admin-tunable, self-hosted) rejects the
// WHOLE request, not just the excess files, when a chunk exceeds it. Each
// drain pass caps chunks at the limit /health/features reports; when that is
// unavailable, the limit is learned from the 400 and cached here at module
// scope so later passes stop re-discovering it via a failed request.
let effectiveChunkSize = BULK_UPLOAD_CHUNK_SIZE;

export interface TerminalRecord {
  id: string;
  filename: string;
  size: number;
  lastError: string | null;
  errorCode: BulkUploadErrorCode | null;
  retryable: boolean;
}

export interface DrainState {
  draining: boolean;
  remaining: number;
  terminalRecords: TerminalRecord[];
  storagePersisted: boolean | null;
}

type Listener = (state: DrainState) => void;

let queryClient: QueryClient | null = null;
let isDraining = false;
const listeners = new Set<Listener>();
let beforeUnloadRegistered = false;

function onBeforeUnload(e: BeforeUnloadEvent) {
  // preventDefault() alone doesn't surface the confirmation dialog in every
  // browser - some still require the legacy returnValue assignment.
  e.preventDefault();
  e.returnValue = '';
}

async function computeState(): Promise<DrainState> {
  const records = await getPendingUploads();
  const remaining = records.filter((r) => r.status !== 'failed').length;
  const terminalRecords: TerminalRecord[] = records
    .filter((r) => r.terminal)
    .map((r) => {
      const errorCode = r.errorCode ?? null;
      return {
        id: r.id,
        filename: r.filename,
        size: r.size,
        lastError: r.lastError,
        errorCode,
        retryable: isRetryable(errorCode),
      };
    });
  const storagePersisted = await getStoragePersisted();

  if (typeof window !== 'undefined') {
    if (remaining > 0 && !beforeUnloadRegistered) {
      window.addEventListener('beforeunload', onBeforeUnload);
      beforeUnloadRegistered = true;
    } else if (remaining === 0 && beforeUnloadRegistered) {
      window.removeEventListener('beforeunload', onBeforeUnload);
      beforeUnloadRegistered = false;
    }
  }

  return { draining: isDraining, remaining, terminalRecords, storagePersisted };
}

async function emit(): Promise<void> {
  const state = await computeState();
  listeners.forEach((listener) => listener(state));
}

export function init(client: QueryClient): void {
  queryClient = client;
  effectiveChunkSize = BULK_UPLOAD_CHUNK_SIZE;
}

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export async function getState(): Promise<DrainState> {
  return computeState();
}

async function uploadChunk(chunk: QueuedUpload[]): Promise<BulkUploadResponse> {
  const formData = new FormData();
  chunk.forEach((record) => formData.append('images', record.file, record.filename));
  formData.append('skip_ai', String(chunk[0]?.skipAi ?? false));
  chunk.forEach((record) => formData.append('upload_keys', record.id));
  if (chunk.some((record) => record.groupKey)) {
    chunk.forEach((record) => formData.append('group_keys', record.groupKey ?? ''));
  }

  const token = getAccessToken();
  const response = await fetch(`${API_BASE_PATH}/items/bulk`, {
    method: 'POST',
    body: formData,
    credentials: 'include',
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });

  if (!response.ok) {
    if (response.status === 413) {
      throw new PayloadTooLargeError();
    }
    if (response.status === 400) {
      const body = await response.json().catch(() => null);
      const limit = bulkUploadLimitFromBody(body);
      if (limit !== null) {
        throw new BulkLimitExceededError(limit);
      }
    }
    throw new Error(`Bulk upload request failed with status ${response.status}`);
  }
  return response.json();
}

async function uploadChunkWithinServerLimit(chunk: QueuedUpload[]): Promise<BulkUploadResponse> {
  try {
    return await uploadChunk(chunk);
  } catch (error) {
    if (
      error instanceof BulkLimitExceededError &&
      error.limit > 0 &&
      error.limit < chunk.length &&
      queuedUnits(chunk).length > 1
    ) {
      effectiveChunkSize = Math.min(effectiveChunkSize, error.limit);
      const responses: BulkUploadResponse[] = [];
      for (const part of packUnits(queuedUnits(chunk), { maxFiles: error.limit })) {
        responses.push(await uploadChunkWithinServerLimit(part));
      }
      return mergeBulkUploadResponses(responses);
    }
    throw error;
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Upload failed';
}

async function withFileInMemory(record: QueuedUpload): Promise<QueuedUpload> {
  const bytes = await record.file.arrayBuffer();
  return { ...record, file: new Blob([bytes], { type: record.file.type }) };
}

function idsOf(records: { id: string }[]): string[] {
  return records.map((record) => record.id);
}

async function failChunk(chunk: QueuedUpload[], error: unknown): Promise<void> {
  const message = errorMessage(error);
  // A 413 for a chunk of one item means that item alone is over the proxy's
  // body limit, so resending it can never succeed.
  const units = queuedUnits(chunk);
  if (error instanceof PayloadTooLargeError && units.length === 1) {
    await markTerminal(idsOf(chunk), message, chunk.length > 1 ? 'group_too_large' : 'too_large');
    return;
  }
  // Decided per item, so its photos are given up or tried again together.
  const isExhausted = (unit: QueuedUpload[]) =>
    Math.max(...unit.map((record) => record.attempts)) + 1 >= MAX_ATTEMPTS;
  await markTerminal(idsOf(units.filter(isExhausted).flat()), message);
  await markRetryable(idsOf(units.filter((unit) => !isExhausted(unit)).flat()), message);
}

async function drainOnce(): Promise<boolean> {
  const records = await getPendingUploads();
  // A record left 'uploading' means a previous drain (this tab or another)
  // died mid-chunk. Safe to resend unconditionally - the upload_key unique
  // constraint on the backend makes a duplicate send a no-op, not a
  // duplicate item, so no cross-drain coordination is needed here.
  //
  // A retried 'pending' record (attempts > 0) is gated by a linear backoff
  // on updatedAt so a persistent failure doesn't burn through MAX_ATTEMPTS
  // in a single tight loop within one startDrain() call - each attempt
  // needs its own drain pass, not just its own loop iteration.
  const now = Date.now();
  const isReady = (r: QueuedUpload) =>
    r.status === 'uploading' ||
    r.attempts === 0 ||
    now - r.updatedAt >= r.attempts * RETRY_BACKOFF_BASE_MS;
  // The photos of one item wait for each other, because sending some of them
  // would make an item without the rest.
  const actionable = queuedUnits(records.filter((r) => r.status !== 'failed')).filter((unit) =>
    unit.every(isReady)
  );
  if (actionable.length === 0) return false;

  // A chunk request carries one skip_ai value - keep chunks homogeneous
  // rather than threading a per-file flag through the endpoint.
  const skipAi = actionable[0][0].skipAi;
  const matching = actionable.filter((unit) => unit[0].skipAi === skipAi);
  const serverLimit = queryClient ? await fetchBulkUploadLimit(queryClient) : null;
  const maxFiles = Math.min(effectiveChunkSize, serverLimit ?? effectiveChunkSize);
  const [chunk] = packUnits(matching, {
    maxFiles,
    maxBytes: BULK_UPLOAD_MAX_BYTES,
    sizeOf: (record) => record.size,
  });

  // Firefox stops reading a Blob from IndexedDB once its record is written again
  // (Mozilla bug 1541864) and Safari can send one as an empty body, so the bytes
  // are copied before markUploading rewrites the records.
  let sendable: QueuedUpload[];
  try {
    sendable = await Promise.all(chunk.map(withFileInMemory));
  } catch (error) {
    await failChunk(chunk, error);
    await emit();
    return true;
  }

  await markUploading(idsOf(chunk));
  await emit();

  try {
    const response = await uploadChunkWithinServerLimit(sendable);
    await settleUploads(
      response.results.slice(0, chunk.length).map((result, idx) => ({
        id: chunk[idx].id,
        failure:
          result.success || result.duplicate
            ? undefined
            : { error: result.error ?? 'Upload failed', errorCode: result.error_code ?? null },
      }))
    );
  } catch (error) {
    await failChunk(chunk, error);
  }

  if (queryClient) invalidateItemListCaches(queryClient);
  await emit();
  return true;
}

let rescheduleTimer: ReturnType<typeof setTimeout> | null = null;

function clearReschedule(): void {
  if (rescheduleTimer !== null) {
    clearTimeout(rescheduleTimer);
    rescheduleTimer = null;
  }
}

// When every pending record is inside its retry backoff window, drainOnce()
// has nothing actionable and returns false, so the loop below exits and
// isDraining flips back to false - correctly, so the UI doesn't show a
// spinner for the whole backoff wait. But without this, nothing ever calls
// startDrain() again except a page reload or new items being added, so a
// batch that all landed in backoff at once (e.g. every record in a chunk hit
// the same network failure) wedges permanently. This finds the soonest a
// record becomes actionable and arms a timer to resume then.
async function nextBackoffDelayMs(): Promise<number | null> {
  const records = await getPendingUploads();
  const now = Date.now();
  let minDelay: number | null = null;
  for (const record of records) {
    if (record.status !== 'pending' || record.attempts === 0) continue;
    const readyAt = record.updatedAt + record.attempts * RETRY_BACKOFF_BASE_MS;
    const delay = readyAt - now;
    if (delay > 0 && (minDelay === null || delay < minDelay)) {
      minDelay = delay;
    }
  }
  return minDelay;
}

export async function startDrain(): Promise<void> {
  if (isDraining) return;
  clearReschedule();
  isDraining = true;
  await emit();
  try {
    await purgeAbandoned();
    // eslint-disable-next-line no-constant-condition
    while (true) {
      const madeProgress = await drainOnce();
      if (!madeProgress) break;
    }
  } finally {
    isDraining = false;
    await emit();
  }

  const delay = await nextBackoffDelayMs();
  if (delay !== null) {
    rescheduleTimer = setTimeout(() => {
      rescheduleTimer = null;
      void startDrain();
    }, delay);
  }
}

export async function retry(id: string): Promise<void> {
  const records = await getPendingUploads();
  const groupKey = records.find((r) => r.id === id)?.groupKey;
  // Retrying one photo of an item retries the item, or it would come back in pieces.
  const siblings = records.filter(
    (r) => groupKey && r.groupKey === groupKey && r.terminal && isRetryable(r.errorCode ?? null)
  );
  await markPendingForRetry([id, ...idsOf(siblings)]);
  void startDrain();
}

export async function retryAll(): Promise<void> {
  const { terminalRecords } = await computeState();
  await markPendingForRetry(idsOf(terminalRecords.filter((r) => r.retryable)));
  void startDrain();
}

export async function dismiss(id: string): Promise<void> {
  await dismissRecord(id);
  await emit();
}

export async function dismissAll(): Promise<void> {
  const { terminalRecords } = await computeState();
  await dismissRecord(idsOf(terminalRecords));
  await emit();
}

export async function cancelAll(): Promise<void> {
  // Unlike dismissAll (terminal records only), this also clears records
  // stuck in 'pending'/'uploading' - the only recovery path for a record
  // whose durable write to IndexedDB never actually landed, so it never
  // becomes terminal on its own.
  clearReschedule();
  const records = await getPendingUploads();
  await dismissRecord(idsOf(records));
  await emit();
}
