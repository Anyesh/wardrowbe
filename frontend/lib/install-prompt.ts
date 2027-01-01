/** Chromium's own install prompt, which the DOM types leave out. */
export interface InstallPromptEvent extends Event {
  prompt: () => Promise<unknown>;
}

let offered: InstallPromptEvent | null = null;
const listeners = new Set<() => void>();

function set(event: InstallPromptEvent | null) {
  offered = event;
  listeners.forEach((listener) => listener());
}

// The browser offers it once per visit, often while the user is still being signed in, so it is
// caught as soon as this file loads and kept for whoever shows it.
if (typeof window !== 'undefined') {
  window.addEventListener('beforeinstallprompt', (event) => {
    if (!window.matchMedia('(pointer: coarse)').matches) return;
    event.preventDefault();
    set(event as InstallPromptEvent);
  });
}

export function subscribeInstallPrompt(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getInstallPrompt(): InstallPromptEvent | null {
  return offered;
}

/** Forgets the prompt, which the browser lets be used only once. */
export function clearInstallPrompt() {
  set(null);
}
