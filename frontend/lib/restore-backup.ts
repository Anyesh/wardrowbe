import { api, ApiError, NetworkError } from '@/lib/api';

const RESTORE = '/users/me/backup/restore';
const CHUNK_ATTEMPTS = 3;

export type RestoreMode = 'merge' | 'replace';

interface ContentCount {
  items: number;
  outfits: number;
}

export interface RestorePreview {
  uploadId: string;
  backup: {
    created_at: string | null;
    items: number;
    outfits: number;
    photos: number;
    missing_photos: number;
  };
  current: ContentCount;
  // What adding the backup to the account would bring in; the rest is there already.
  new: ContentCount;
}

// Sending the same chunk again is safe: the server writes it at its offset.
async function sendChunk(url: string, chunk: Blob): Promise<void> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      await api.putBlob(url, chunk);
      return;
    } catch (error) {
      if (!(error instanceof NetworkError) || attempt === CHUNK_ATTEMPTS) throw error;
    }
  }
}

export async function uploadBackup(
  file: File,
  onProgress: (percent: number) => void
): Promise<RestorePreview> {
  const { upload_id: uploadId, chunk_size: chunkSize } = await api.post<{
    upload_id: string;
    chunk_size: number;
  }>(RESTORE, { size: file.size });
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    const end = Math.min(offset + chunkSize, file.size);
    await sendChunk(`${RESTORE}/${uploadId}/content?offset=${offset}`, file.slice(offset, end));
    onProgress(Math.round((end / file.size) * 100));
  }
  const preview = await api.get<Omit<RestorePreview, 'uploadId'>>(`${RESTORE}/${uploadId}`);
  return { ...preview, uploadId };
}

export function applyRestore(
  uploadId: string,
  mode: RestoreMode
): Promise<{ added: ContentCount | null }> {
  return api.post(`${RESTORE}/${uploadId}/apply`, { mode });
}

// The connection dropped, or a proxy stopped waiting, while the server was restoring.
export function isOutcomeUnknown(error: unknown): boolean {
  return (
    error instanceof NetworkError ||
    (error instanceof ApiError && [502, 503, 504].includes(error.status))
  );
}

export function discardUpload(): Promise<void> {
  return api.delete(RESTORE);
}
