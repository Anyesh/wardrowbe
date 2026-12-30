// Plenty to tell garments apart, and far less to send than the original.
const MAX_SIDE_PX = 800;
const JPEG_QUALITY = 0.85;

// A small JPEG copy, or the file itself where the browser cannot decode it (HEIC outside
// Safari), which the server can still read.
export async function shrinkPhoto(file: File): Promise<File> {
  if (typeof createImageBitmap !== 'function') return file;
  try {
    const bitmap = await createImageBitmap(file);
    try {
      const scale = Math.min(1, MAX_SIDE_PX / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext('2d');
      if (!context) return file;
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise<Blob | null>((resolve) =>
        canvas.toBlob(resolve, 'image/jpeg', JPEG_QUALITY)
      );
      // Renamed because the server picks its decoder by the extension.
      return blob ? new File([blob], 'photo.jpg', { type: 'image/jpeg' }) : file;
    } finally {
      bitmap.close();
    }
  } catch {
    return file;
  }
}
