import { describe, expect, it } from 'vitest';

import { borderColour, cacheKey, clearBackground } from '@/lib/studio/cutout';

const WHITE = [255, 255, 255];
const DARK = [40, 60, 80];
const GREY_GREEN = [228, 232, 222];
const PINK = [236, 90, 160];
const COLOURS: Record<string, number[]> = {
  w: WHITE,
  d: DARK,
  g: GREY_GREEN,
  p: PINK,
  r: [200, 40, 40],
  b: [30, 30, 200],
  y: [230, 210, 30],
};

// Builds an RGBA buffer from rows of pixels named by their letter in COLOURS.
function image(rows: string[]) {
  const height = rows.length;
  const width = rows[0].length;
  const data = new Uint8ClampedArray(width * height * 4);
  rows.forEach((row, y) =>
    row.split('').forEach((cell, x) => {
      const o = (y * width + x) * 4;
      data.set([...COLOURS[cell], 255], o);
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
    expect(clearBackground(img.data, img.width, img.height)).toBe(true);

    expect(img.alpha(0, 0)).toBe(0);
    expect(img.alpha(4, 2)).toBe(0);
    // The white logo enclosed by the garment stays opaque.
    expect(img.alpha(2, 2)).toBe(255);
    // A dark garment pixel next to the background is not faded.
    expect(img.alpha(1, 1)).toBe(255);
  });

  it('clears a plain background of another colour', () => {
    const img = image([
      'ggggg',
      'gpppg',
      'gpwpg',
      'gpppg',
      'ggggg',
    ]);
    expect(clearBackground(img.data, img.width, img.height)).toBe(true);

    expect(img.alpha(0, 0)).toBe(0);
    expect(img.alpha(4, 4)).toBe(0);
    expect(img.alpha(1, 1)).toBe(255);
    expect(img.alpha(2, 2)).toBe(255);
  });

  it('clears the white around a garment that reaches the edges of the photo', () => {
    const img = image([
      'wwddddww',
      'wwddddww',
      'wddddddw',
      'wwddddww',
      'wwddddww',
    ]);
    expect(clearBackground(img.data, img.width, img.height)).toBe(true);
    expect(img.alpha(0, 0)).toBe(0);
    expect(img.alpha(3, 0)).toBe(255);
  });

  it('leaves a close-up of the fabric untouched', () => {
    const img = image(['bbbb', 'bbbb', 'bbbb']);
    expect(clearBackground(img.data, img.width, img.height)).toBe(false);
    expect(Array.from(img.data).filter((_, i) => i % 4 === 3)).toEqual(Array(12).fill(255));
  });

  it('leaves a photo whose border is not one colour untouched', () => {
    const img = image([
      'rbyrb',
      'ypppy',
      'bpppr',
      'rybry',
    ]);
    expect(clearBackground(img.data, img.width, img.height)).toBe(false);
    expect(Array.from(img.data).filter((_, i) => i % 4 === 3)).toEqual(Array(20).fill(255));
  });

  it('fades a light garment edge that touches the background', () => {
    const img = image(['www', 'wdw', 'www']);
    const centre = (1 * 3 + 1) * 4;
    img.data.set([215, 215, 215], centre);
    clearBackground(img.data, img.width, img.height);
    const alpha = img.data[centre + 3];
    expect(alpha).toBeGreaterThan(0);
    expect(alpha).toBeLessThan(255);
  });
});

describe('borderColour', () => {
  it('reads the colour shared by most of the border', () => {
    const img = image(['gggg', 'gddg', 'gddg', 'gggd']);
    expect(borderColour(img.data, img.width, img.height)).toEqual(GREY_GREEN);
  });

  it('finds none on a border of many colours', () => {
    const img = image(['rbyr', 'bddy', 'yddb', 'rbyr']);
    expect(borderColour(img.data, img.width, img.height)).toBeNull();
  });
});

describe('cacheKey', () => {
  it('names a photo by its path, whatever the signature of the URL', () => {
    expect(cacheKey('/api/v1/images/u/a_medium.jpg?expires=1&sig=x')).toBe(
      cacheKey('/api/v1/images/u/a_medium.jpg?expires=2&sig=y')
    );
    expect(cacheKey('/api/v1/images/u/a_medium.jpg?sig=x')).not.toBe(
      cacheKey('/api/v1/images/u/b_medium.jpg?sig=x')
    );
  });
});
