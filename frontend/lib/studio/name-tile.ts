const TILE_SIZE = 400;
const PADDING = 24;
const FONT_SIZE = 40;
const LINE_HEIGHT = 48;

function wrap(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const lines: string[] = [];
  for (const word of text.split(/\s+/)) {
    const last = lines[lines.length - 1];
    if (last !== undefined && ctx.measureText(`${last} ${word}`).width <= maxWidth) {
      lines[lines.length - 1] = `${last} ${word}`;
    } else {
      lines.push(word);
    }
  }
  return lines;
}

/** A plain square carrying the garment's name, drawn where its photo is missing. */
export function nameTile(name: string): HTMLCanvasElement {
  const canvas = document.createElement('canvas');
  canvas.width = TILE_SIZE;
  canvas.height = TILE_SIZE;
  const ctx = canvas.getContext('2d');
  if (!ctx) return canvas;
  ctx.fillStyle = '#eeeeee';
  ctx.fillRect(0, 0, TILE_SIZE, TILE_SIZE);
  ctx.fillStyle = '#525252';
  ctx.font = `${FONT_SIZE}px sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  const maxWidth = TILE_SIZE - 2 * PADDING;
  const lines = wrap(ctx, name, maxWidth);
  const top = TILE_SIZE / 2 - ((lines.length - 1) * LINE_HEIGHT) / 2;
  lines.forEach((line, i) => {
    ctx.fillText(line, TILE_SIZE / 2, top + i * LINE_HEIGHT, maxWidth);
  });
  return canvas;
}
