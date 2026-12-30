import type { BulkUploadErrorCode } from '@/lib/hooks/use-items';
import { toUnits } from '@/lib/upload-units';

const DB_NAME = 'wardrobe_upload_queue';
const DB_VERSION = 1;
const STORE_NAME = 'pending_uploads';
const META_STORE_NAME = 'meta';
const ABANDONED_TTL_MS = 90 * 24 * 60 * 60 * 1000;

export type UploadStatus = 'pending' | 'uploading' | 'done' | 'failed';

export interface QueuedUpload {
  id: string;
  file: Blob;
  filename: string;
  size: number;
  lastModified: number;
  skipAi: boolean;
  addedAt: number;
  updatedAt: number;
  status: UploadStatus;
  attempts: number;
  lastError: string | null;
  // Optional because records queued before error codes existed are still in IndexedDB.
  errorCode?: BulkUploadErrorCode | null;
  terminal: boolean;
  // Set on the photos of one item: they share the key, and the index puts the main photo first.
  groupKey?: string;
  groupIndex?: number;
}

function hasIndexedDb(): boolean {
  return typeof indexedDB !== 'undefined';
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains(META_STORE_NAME)) {
        db.createObjectStore(META_STORE_NAME, { keyPath: 'key' });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function reqToPromise<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function txDone(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error ?? new Error('IndexedDB transaction aborted'));
  });
}

async function withStore<T>(
  mode: IDBTransactionMode,
  storeName: string,
  fn: (store: IDBObjectStore) => IDBRequest<T> | Promise<T>
): Promise<T> {
  const db = await openDb();
  try {
    const tx = db.transaction(storeName, mode);
    const store = tx.objectStore(storeName);
    const result = fn(store);
    const resultPromise = result instanceof IDBRequest ? reqToPromise(result) : result;
    // Wait for transaction commit, not just the request's own onsuccess -
    // Safari can back a request's onsuccess without the transaction ever
    // reaching oncomplete if the page is backgrounded mid-write, silently
    // dropping the write while callers believe it durably landed.
    const [value] = await Promise.all([resultPromise, txDone(tx)]);
    return value;
  } finally {
    db.close();
  }
}

async function putRecord(record: QueuedUpload): Promise<void> {
  await withStore('readwrite', STORE_NAME, (store) => store.put(record));
}

async function getAllRecords(): Promise<QueuedUpload[]> {
  return withStore('readonly', STORE_NAME, (store) => store.getAll());
}

// One transaction for the whole change, so a drain in this or another tab, or one resumed after
// the tab was closed, never finds only some photos of an item changed.
async function changeRecords(
  change: (records: QueuedUpload[], store: IDBObjectStore) => void
): Promise<void> {
  await withStore(
    'readwrite',
    STORE_NAME,
    (store) =>
      new Promise<void>((resolve, reject) => {
        const all: IDBRequest<QueuedUpload[]> = store.getAll();
        all.onerror = () => reject(all.error);
        all.onsuccess = () => {
          try {
            change(all.result, store);
            resolve();
          } catch (error) {
            reject(error);
            store.transaction.abort();
          }
        };
      })
  );
}

type Ids = string | readonly string[];

async function updateRecords(
  ids: Ids,
  update: (record: QueuedUpload) => Partial<QueuedUpload>
): Promise<void> {
  const wanted = new Set(typeof ids === 'string' ? [ids] : ids);
  const updatedAt = Date.now();
  await changeRecords((records, store) =>
    records
      .filter((record) => wanted.has(record.id))
      .forEach((record) => store.put({ ...record, ...update(record), updatedAt }))
  );
}

async function deleteRecords(ids: Ids): Promise<void> {
  const unwanted = typeof ids === 'string' ? [ids] : ids;
  await changeRecords((_, store) => unwanted.forEach((id) => store.delete(id)));
}

async function getMeta(key: string): Promise<unknown> {
  const row = await withStore('readonly', META_STORE_NAME, (store) => store.get(key));
  return (row as { key: string; value: unknown } | undefined)?.value;
}

async function setMeta(key: string, value: unknown): Promise<void> {
  await withStore('readwrite', META_STORE_NAME, (store) => store.put({ key, value }));
}

export async function requestPersistedStorage(): Promise<boolean> {
  if (typeof navigator === 'undefined' || !navigator.storage?.persist) {
    return false;
  }
  try {
    const granted = await navigator.storage.persist();
    if (hasIndexedDb()) {
      await setMeta('storagePersisted', granted);
    }
    return granted;
  } catch {
    return false;
  }
}

export async function getStoragePersisted(): Promise<boolean | null> {
  if (!hasIndexedDb()) return null;
  try {
    const value = await getMeta('storagePersisted');
    return typeof value === 'boolean' ? value : null;
  } catch {
    return null;
  }
}

export async function estimateQuota(): Promise<{ quota: number; usage: number } | null> {
  if (typeof navigator === 'undefined' || !navigator.storage?.estimate) {
    return null;
  }
  try {
    const { quota, usage } = await navigator.storage.estimate();
    if (quota === undefined || usage === undefined) return null;
    return { quota, usage };
  } catch {
    return null;
  }
}

// crypto.randomUUID only exists on HTTPS and localhost, and a self-hosted wardrobe is often
// opened over plain HTTP on the home network.
function newUploadId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

function isSameFile(record: QueuedUpload, file: File): boolean {
  return (
    !record.terminal &&
    record.filename === file.name &&
    record.size === file.size &&
    record.lastModified === file.lastModified
  );
}

async function findReusableRecord(file: File): Promise<QueuedUpload | undefined> {
  const records = await getAllRecords();
  return records.find((r) => !r.groupKey && isSameFile(r, file));
}

function newRecord(file: File, skipAi: boolean, now: number = Date.now()): QueuedUpload {
  return {
    id: newUploadId(),
    file,
    filename: file.name,
    size: file.size,
    lastModified: file.lastModified,
    skipAi,
    addedAt: now,
    updatedAt: now,
    status: 'pending',
    attempts: 0,
    lastError: null,
    errorCode: null,
    terminal: false,
  };
}

// The items a list of records will become, each with its main photo first.
export function queuedUnits(records: readonly QueuedUpload[]): QueuedUpload[][] {
  return toUnits(records, (r) => r.groupKey).map((unit) =>
    [...unit].sort((a, b) => (a.groupIndex ?? 0) - (b.groupIndex ?? 0))
  );
}

async function stageGroup(files: File[], skipAi: boolean, groupKey: string): Promise<string[]> {
  const now = Date.now();
  const records = files.map((file, groupIndex) => ({
    ...newRecord(file, skipAi, now),
    groupKey,
    groupIndex,
  }));
  let staged: QueuedUpload[] = records;
  await changeRecords((queued, store) => {
    const covered = queuedUnits(queued).filter((unit) =>
      unit.every((record) => files.some((file) => isSameFile(record, file)))
    );
    const same = covered.find(
      (unit) =>
        unit.length === files.length && unit.every((record, i) => isSameFile(record, files[i]))
    );
    if (same) {
      staged = same;
      return;
    }
    // Still waiting in another arrangement: this one replaces it, or its main photo would
    // be uploaded first and this item refused as a duplicate.
    covered
      .filter((unit) => unit.every((record) => record.status === 'pending'))
      .flat()
      .forEach((record) => store.delete(record.id));
    records.forEach((record) => store.put(record));
  });
  return staged.map((record) => record.id);
}

export async function enqueueFiles(
  files: File[],
  skipAi: boolean,
  // Same order as files. Files sharing a key are photos of one item, main photo first.
  groupKeys: (string | undefined)[] = []
): Promise<{ staged: string[]; unprotected: File[] }> {
  if (!hasIndexedDb()) {
    return { staged: [], unprotected: files };
  }

  if ((await getStoragePersisted()) === null) {
    await requestPersistedStorage();
  }

  const staged: string[] = [];
  const unprotected: File[] = [];

  const entries = files.map((file, index) => ({ file, groupKey: groupKeys[index] }));
  for (const unit of toUnits(entries, (entry) => entry.groupKey)) {
    const [{ file, groupKey }] = unit;
    const unitFiles = unit.map((entry) => entry.file);
    try {
      if (groupKey && unit.length > 1) {
        staged.push(...(await stageGroup(unitFiles, skipAi, groupKey)));
        continue;
      }

      const reusable = await findReusableRecord(file);
      if (reusable) {
        staged.push(reusable.id);
        continue;
      }

      const record = newRecord(file, skipAi);
      await putRecord(record);
      staged.push(record.id);
    } catch {
      // QuotaExceededError or any other staging failure - this file can't be
      // made durable, so it falls through to the caller's non-durable path
      // instead of losing it silently.
      unprotected.push(...unitFiles);
    }
  }

  return { staged, unprotected };
}

export async function getPendingUploads(): Promise<QueuedUpload[]> {
  if (!hasIndexedDb()) return [];
  const records = await getAllRecords();
  return records.filter((r) => r.status !== 'done');
}

// Every function below takes the records of one or several items and changes them all or none.

export async function markUploading(ids: Ids): Promise<void> {
  await updateRecords(ids, () => ({ status: 'uploading' }));
}

export interface UploadOutcome {
  id: string;
  // Absent once the server has the photo; its record, and the blob in it, is then deleted.
  failure?: { error: string; errorCode: BulkUploadErrorCode | null };
}

function terminalFailure(error: string, errorCode: BulkUploadErrorCode | null) {
  return { status: 'failed', terminal: true, lastError: error, errorCode } as const;
}

export async function settleUploads(outcomes: readonly UploadOutcome[]): Promise<void> {
  const byId = new Map(outcomes.map((outcome) => [outcome.id, outcome]));
  const updatedAt = Date.now();
  await changeRecords((records, store) =>
    records.forEach((record) => {
      const outcome = byId.get(record.id);
      if (!outcome) return;
      if (!outcome.failure) {
        store.delete(record.id);
        return;
      }
      const { error, errorCode } = outcome.failure;
      store.put({ ...record, ...terminalFailure(error, errorCode), updatedAt });
    })
  );
}

export async function markRetryable(ids: Ids, error: string): Promise<void> {
  await updateRecords(ids, (record) => ({
    status: 'pending',
    terminal: false,
    attempts: record.attempts + 1,
    lastError: error,
    errorCode: null,
  }));
}

export async function markPendingForRetry(ids: Ids): Promise<void> {
  // A user clicking "retry" on one specific failed file is an explicit,
  // deliberate action - it must run on the next drain pass, not wait out
  // the same backoff that throttles automatic network-failure retries, so
  // this resets attempts rather than incrementing it like markRetryable.
  await updateRecords(ids, () => ({
    status: 'pending',
    terminal: false,
    attempts: 0,
    lastError: null,
    errorCode: null,
  }));
}

export async function markTerminal(
  ids: Ids,
  error: string,
  errorCode: BulkUploadErrorCode | null = null
): Promise<void> {
  await updateRecords(ids, () => terminalFailure(error, errorCode));
}

export async function dismiss(ids: Ids): Promise<void> {
  await deleteRecords(ids);
}

export async function purgeAbandoned(maxAgeMs: number = ABANDONED_TTL_MS): Promise<void> {
  if (!hasIndexedDb()) return;
  const cutoff = Date.now() - maxAgeMs;
  await changeRecords((records, store) =>
    records.filter((r) => r.updatedAt < cutoff).forEach((r) => store.delete(r.id))
  );
}
