/**
 * Garment photos come as JPEGs on a white (or near-white) background, which would hide
 * whatever lies behind a garment on the board. These helpers make that background
 * transparent: only the light pixels connected to the photo's edges are removed, so a
 * white garment, or a white logo inside one, stays opaque.
 */

/** A pixel whose darkest channel is at least this light counts as background. */
export const BACKGROUND_MIN_CHANNEL = 238;
/** Garment pixels touching the background fade out when lighter than this. */
const EDGE_FADE_FROM = 200;

/**
 * Clears, in place, the background of an RGBA buffer: the light pixels reachable from
 * the border without crossing a darker one get alpha 0, and the garment pixels touching
 * them are partly faded according to how light they are, to soften the cut.
 */
export function clearBackground(data: Uint8ClampedArray, width: number, height: number): void {
  const total = width * height;
  if (total === 0) return;
  const isLight = (p: number) => {
    const o = p * 4;
    return Math.min(data[o], data[o + 1], data[o + 2]) >= BACKGROUND_MIN_CHANNEL;
  };

  const background = new Uint8Array(total);
  const stack = new Int32Array(total);
  let top = 0;
  const seed = (p: number) => {
    if (!background[p] && isLight(p)) {
      background[p] = 1;
      stack[top++] = p;
    }
  };
  for (let x = 0; x < width; x++) {
    seed(x);
    seed((height - 1) * width + x);
  }
  for (let y = 0; y < height; y++) {
    seed(y * width);
    seed(y * width + width - 1);
  }
  while (top > 0) {
    const p = stack[--top];
    const x = p % width;
    if (x > 0) seed(p - 1);
    if (x < width - 1) seed(p + 1);
    if (p >= width) seed(p - width);
    if (p < total - width) seed(p + width);
  }

  for (let p = 0; p < total; p++) {
    const o = p * 4;
    if (background[p]) {
      data[o + 3] = 0;
      continue;
    }
    const x = p % width;
    const touchesBackground =
      (x > 0 && background[p - 1]) ||
      (x < width - 1 && background[p + 1]) ||
      (p >= width && background[p - width]) ||
      (p < total - width && background[p + width]);
    if (!touchesBackground) continue;
    const lightest = Math.min(data[o], data[o + 1], data[o + 2]);
    if (lightest > EDGE_FADE_FROM) {
      const fade = (255 - lightest) / (255 - EDGE_FADE_FROM);
      data[o + 3] = Math.round(data[o + 3] * Math.max(0.25, fade));
    }
  }
}

// Each entry holds a full-size canvas, so only the most recent photos are kept.
const CACHE_LIMIT = 60;
const cache = new Map<string, Promise<HTMLCanvasElement | HTMLImageElement>>();

function load(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new window.Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error(`Could not load ${src}`));
    img.src = src;
  });
}

function cutOut(img: HTMLImageElement): HTMLCanvasElement | HTMLImageElement {
  const canvas = document.createElement('canvas');
  canvas.width = img.naturalWidth;
  canvas.height = img.naturalHeight;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  if (!ctx) return img;
  ctx.drawImage(img, 0, 0);
  try {
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height);
    clearBackground(pixels.data, canvas.width, canvas.height);
    ctx.putImageData(pixels, 0, 0);
    return canvas;
  } catch {
    // A photo the page may not read (another origin) is shown as it is.
    return img;
  }
}

/** The photo with its background cleared, computed once per URL. */
export function loadCutout(src: string): Promise<HTMLCanvasElement | HTMLImageElement> {
  let pending = cache.get(src);
  if (pending) {
    // Refresh its place as the most recently used.
    cache.delete(src);
  } else {
    pending = load(src).then(cutOut);
    pending.catch(() => cache.delete(src));
  }
  cache.set(src, pending);
  while (cache.size > CACHE_LIMIT) {
    cache.delete(cache.keys().next().value as string);
  }
  return pending;
}
