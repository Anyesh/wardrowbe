/**
 * Garment photos usually come on a plain background, white or another flat colour, which
 * would hide whatever lies behind a garment on the board. These helpers make that
 * background transparent: the colour is read from the photo's border, and only the pixels
 * of that colour connected to the border are removed, so a garment of the same colour as
 * the background, or a logo inside one, stays opaque.
 */

/** A pixel whose darkest channel is at least this light counts as background on a light photo. */
export const BACKGROUND_MIN_CHANNEL = 238;
/** A pixel within this distance of the border colour, on every channel, counts as background. */
export const BACKGROUND_TOLERANCE = 28;
/** The share of border pixels that must share one colour for the background to count as plain. */
export const PLAIN_BORDER_SHARE = 0.7;
/** The share of the border that must be cleared for the photo to count as cut out. */
export const CUT_OUT_BORDER_SHARE = 0.5;
/** A cut that would leave less than this share of the photo has taken the garment itself. */
const MIN_KEPT_SHARE = 0.1;
const WHITE: [number, number, number] = [255, 255, 255];
/** Garment pixels touching the background fade out when closer to its colour than this. */
const EDGE_FADE_DISTANCE = 56;

function borderPixels(width: number, height: number): number[] {
  const border: number[] = [];
  for (let x = 0; x < width; x++) border.push(x, (height - 1) * width + x);
  for (let y = 1; y < height - 1; y++) border.push(y * width, y * width + width - 1);
  return border;
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

/**
 * The colour of a plain background, read from the border of an RGBA buffer, or null when
 * the border is not mostly one colour (a room, a floor, a pattern).
 */
export function borderColour(
  data: Uint8ClampedArray,
  width: number,
  height: number
): [number, number, number] | null {
  const border = borderPixels(width, height);
  if (border.length === 0) return null;
  const colour = [0, 1, 2].map((c) => median(border.map((p) => data[p * 4 + c]))) as [
    number,
    number,
    number,
  ];
  const matching = border.filter((p) =>
    [0, 1, 2].every((c) => Math.abs(data[p * 4 + c] - colour[c]) <= BACKGROUND_TOLERANCE)
  ).length;
  return matching / border.length >= PLAIN_BORDER_SHARE ? colour : null;
}

/**
 * Clears, in place, the background of an RGBA buffer: the pixels of the background colour
 * reachable from the border without crossing another colour get alpha 0, and the garment
 * pixels touching them are partly faded according to how close they are to it, to soften
 * the cut. When the border has no single colour, often because a large garment reaches the
 * edges, the light pixels are taken as background. A photo that would be cleared almost
 * whole, a close-up of the fabric, is left untouched. Returns whether the photo came out
 * cut out, that is whether most of its border was cleared.
 */
export function clearBackground(data: Uint8ClampedArray, width: number, height: number): boolean {
  const total = width * height;
  if (total === 0) return false;
  const colour = borderColour(data, width, height) ?? WHITE;
  const lightPhoto = Math.min(...colour) >= BACKGROUND_MIN_CHANNEL;
  // How far a pixel is from the background colour: its largest channel difference.
  const distance = (p: number) => {
    const o = p * 4;
    return Math.max(
      Math.abs(data[o] - colour[0]),
      Math.abs(data[o + 1] - colour[1]),
      Math.abs(data[o + 2] - colour[2])
    );
  };
  const isBackground = (p: number) => {
    if (distance(p) <= BACKGROUND_TOLERANCE) return true;
    // On a white photo every near-white pixel is background, even where the light varies.
    const o = p * 4;
    return lightPhoto && Math.min(data[o], data[o + 1], data[o + 2]) >= BACKGROUND_MIN_CHANNEL;
  };

  const background = new Uint8Array(total);
  const stack = new Int32Array(total);
  let top = 0;
  const seed = (p: number) => {
    if (!background[p] && isBackground(p)) {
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

  // A photo of nothing but fabric would be cleared whole: leave it as it is.
  let cleared = 0;
  for (let p = 0; p < total; p++) cleared += background[p];
  if (total - cleared < total * MIN_KEPT_SHARE) return false;

  const border = borderPixels(width, height);
  const cutOut =
    border.filter((p) => background[p]).length / border.length >= CUT_OUT_BORDER_SHARE;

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
    const away = distance(p);
    if (away < EDGE_FADE_DISTANCE) {
      data[o + 3] = Math.round(data[o + 3] * Math.max(0.25, away / EDGE_FADE_DISTANCE));
    }
  }
  return cutOut;
}

/**
 * What the board did with a photo's background: cleared a white one, cleared one of
 * another colour, or kept it because it could not be cleared.
 */
export type PhotoBackground = 'white' | 'coloured' | 'kept';

// Cut-outs of a photo whose background was not white: the photo itself still shows it.
const colouredBackgrounds = new WeakSet<HTMLCanvasElement>();

export function photoBackground(image: HTMLCanvasElement | HTMLImageElement): PhotoBackground {
  if (!(image instanceof HTMLCanvasElement)) return 'kept';
  return colouredBackgrounds.has(image) ? 'coloured' : 'white';
}

// Each entry holds a canvas as large as the photo, so only the most recent ones are kept.
const CACHE_LIMIT = 40;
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
    const colour = borderColour(pixels.data, canvas.width, canvas.height);
    // A photo that could not be cut out comes back as it is, so the board can tell.
    if (!clearBackground(pixels.data, canvas.width, canvas.height)) return img;
    ctx.putImageData(pixels, 0, 0);
    if (colour && Math.min(...colour) < BACKGROUND_MIN_CHANNEL) colouredBackgrounds.add(canvas);
    return canvas;
  } catch {
    // A photo the page may not read (another origin) is shown as it is.
    return img;
  }
}

/**
 * Photo URLs carry a signature that changes with every response, while the path names the
 * photo (a new photo gets a new path), so the path is what the cache remembers.
 */
export function cacheKey(src: string): string {
  return src.split('?')[0];
}

/**
 * The photo with its background cleared, computed once per photo: a canvas when the
 * background was cleared, the photo itself when it could not be.
 */
export function loadCutout(src: string): Promise<HTMLCanvasElement | HTMLImageElement> {
  const key = cacheKey(src);
  let pending = cache.get(key);
  if (pending) {
    // Refresh its place as the most recently used.
    cache.delete(key);
  } else {
    pending = load(src).then(cutOut);
    pending.catch(() => cache.delete(key));
  }
  cache.set(key, pending);
  while (cache.size > CACHE_LIMIT) {
    cache.delete(cache.keys().next().value as string);
  }
  return pending;
}
