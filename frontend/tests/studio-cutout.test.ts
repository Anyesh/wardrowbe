import { describe, expect, it } from 'vitest';

import { clearBackground } from '@/lib/studio/cutout';

const WHITE = [255, 255, 255];
const DARK = [40, 60, 80];

// Builds an RGBA buffer from rows of 'w' (white) and 'd' (dark) pixels.
function image(rows: string[]) {
  const height = rows.length;
  const width = rows[0].length;
  const data = new Uint8ClampedArray(width * height * 4);
  rows.forEach((row, y) =>
    row.split('').forEach((cell, x) => {
      const o = (y * width + x) * 4;
      data.set([...(cell === 'd' ? DARK : WHITE), 255], o);
    })
  );
  const alpha = (x: number, y: number) => data[(y * width + x) * 4 + 3];
  return { data, width, height, alpha };
}

describe('clearBackground', () => {
  it('clears the white around a garment but keeps the white inside it', () => {
    const img = image([
      'wwwww',
      'wdddw',
      'wdwdw',
      'wdddw',
      'wwwww',
    ]);
    clearBackground(img.data, img.width, img.height);

    expect(img.alpha(0, 0)).toBe(0);
    expect(img.alpha(4, 2)).toBe(0);
    // The white logo enclosed by the garment stays opaque.
    expect(img.alpha(2, 2)).toBe(255);
    // A dark garment pixel next to the background is not faded.
    expect(img.alpha(1, 1)).toBe(255);
  });

  it('leaves a photo without a light border untouched', () => {
    const img = image(['ddd', 'dwd', 'ddd']);
    clearBackground(img.data, img.width, img.height);
    expect(Array.from(img.data).filter((_, i) => i % 4 === 3)).toEqual(Array(9).fill(255));
  });

  it('fades a light garment edge that touches the background', () => {
    const img = image(['www', 'wdw', 'www']);
    const centre = (1 * 3 + 1) * 4;
    img.data.set([230, 230, 230], centre);
    clearBackground(img.data, img.width, img.height);
    const alpha = img.data[centre + 3];
    expect(alpha).toBeGreaterThan(0);
    expect(alpha).toBeLessThan(255);
  });
});
