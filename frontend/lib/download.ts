export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  // Some browsers resolve the blob URL after click() returns, so it is freed a moment later.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
