import { ITEM_ROLE } from '@/lib/studio/canonical-order';

/** The board keeps a 4:5 (portrait) ratio at every size. */
export const BOARD_ASPECT = 4 / 5;

/** Garments cannot shrink below, or grow past, these fractions of the board width. */
export const MIN_PLACEMENT_WIDTH = 0.08;
export const MAX_PLACEMENT_WIDTH = 1;

/**
 * Where a garment sits on the board, independent of the board's pixel size:
 * cx and cy are the centre as fractions of the board width and height, w is the
 * garment width as a fraction of the board width (its height follows the photo's
 * aspect ratio) and z is its stacking order, 0 at the back.
 */
export interface BoardPlacement {
  cx: number;
  cy: number;
  w: number;
  z: number;
}

export type BoardLayout = Record<string, BoardPlacement>;

interface Slot {
  cx: number;
  cy: number;
  w: number;
}

// Laid out like a flat lay: tops above the trousers, shoes at the bottom, the
// outer layer beside the top so both stay visible.
const ROLE_SLOT: Record<string, Slot> = {
  full_body: { cx: 0.5, cy: 0.42, w: 0.6 },
  base_top: { cx: 0.36, cy: 0.24, w: 0.52 },
  mid_layer: { cx: 0.64, cy: 0.24, w: 0.52 },
  suit: { cx: 0.66, cy: 0.3, w: 0.54 },
  outer_layer: { cx: 0.68, cy: 0.3, w: 0.54 },
  bottom: { cx: 0.47, cy: 0.6, w: 0.46 },
  legwear: { cx: 0.47, cy: 0.62, w: 0.38 },
  footwear: { cx: 0.5, cy: 0.88, w: 0.4 },
  socks: { cx: 0.18, cy: 0.88, w: 0.22 },
  neckwear: { cx: 0.15, cy: 0.12, w: 0.24 },
  accessory: { cx: 0.85, cy: 0.7, w: 0.24 },
};

const FALLBACK_SLOT: Slot = { cx: 0.5, cy: 0.5, w: 0.3 };

// Back to front: what is worn underneath is drawn first.
const ROLE_DEPTH: Record<string, number> = {
  legwear: 0,
  socks: 1,
  bottom: 2,
  footwear: 3,
  full_body: 4,
  base_top: 5,
  mid_layer: 6,
  suit: 7,
  outer_layer: 8,
  neckwear: 9,
  accessory: 10,
};

const SAME_SLOT_OFFSET = 0.07;

// Room left between a garment's frame and the board edge, so its handles stay in view.
const FIT_MARGIN = 0.02;

function roleOf(type: string): string | undefined {
  return ITEM_ROLE[type];
}

function depthOf(type: string): number {
  const role = roleOf(type);
  return role !== undefined ? (ROLE_DEPTH[role] ?? 11) : 11;
}

export function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/**
 * The size, in pixels, a garment photo is drawn at: as wide as its placement says, and as
 * tall as its own proportions need, so a long coat or a dress is never cropped.
 */
export function garmentSize(
  placementWidth: number,
  boardWidth: number,
  photoWidth: number,
  photoHeight: number
): { width: number; height: number } {
  const width = placementWidth * boardWidth;
  const height = photoWidth > 0 ? (width * photoHeight) / photoWidth : width;
  return { width, height };
}

/** Renumbers z to 0..n-1 keeping the current order, so z stays compact. */
function normalizeZ(layout: BoardLayout): BoardLayout {
  const ids = Object.keys(layout).sort((a, b) => layout[a].z - layout[b].z);
  const next: BoardLayout = {};
  ids.forEach((id, z) => {
    next[id] = { ...layout[id], z };
  });
  return next;
}

/** The nearest centre, along one axis, that keeps a garment of this half size on the board. */
function fitCentre(centre: number, half: number): number {
  return half + FIT_MARGIN >= 0.5
    ? 0.5
    : clamp(centre, half + FIT_MARGIN, 1 - half - FIT_MARGIN);
}

/**
 * The starting place for a garment that has none yet: the slot for its role, shifted down
 * and right until no garment of the same role is there. Places are compared across the board
 * only, because fitting a tall photo on the board moves a garment up or down.
 */
export function autoPlacement(
  item: { id: string; type: string },
  others: Array<{ id: string; type: string; cx: number }>
): Omit<BoardPlacement, 'z'> {
  const role = roleOf(item.type);
  const slot = (role && ROLE_SLOT[role]) || FALLBACK_SLOT;
  const sameRole = others.filter((o) => o.id !== item.id && roleOf(o.type) === role);
  const isFree = (step: number) => {
    const cx = fitCentre(slot.cx + step * SAME_SLOT_OFFSET, slot.w / 2);
    return sameRole.every((o) => Math.abs(o.cx - cx) >= SAME_SLOT_OFFSET / 2);
  };
  let step = 0;
  while (step < sameRole.length && !isFree(step)) step++;
  const shift = step * SAME_SLOT_OFFSET;
  return {
    cx: clamp(slot.cx + shift, 0.05, 0.95),
    cy: clamp(slot.cy + shift, 0.05, 0.95),
    w: slot.w,
  };
}

/**
 * Returns a layout holding exactly the given items: keeps the placement of the
 * ones already laid out, drops the ones no longer there and auto-places the new
 * ones, slotting each into the stack by role (a new top goes above the trousers
 * even if they were brought forward earlier, but below an outer layer).
 */
export function syncLayout(
  items: Array<{ id: string; type: string }>,
  layout: BoardLayout
): BoardLayout {
  const present = new Set(items.map((i) => i.id));
  const typeById = new Map(items.map((i) => [i.id, i.type]));

  const kept = Object.keys(layout)
    .filter((id) => present.has(id))
    .sort((a, b) => layout[a].z - layout[b].z);
  const stack: string[] = [...kept];
  const placed: BoardLayout = {};
  kept.forEach((id) => {
    placed[id] = layout[id];
  });

  const laidOut = items
    .filter((i) => placed[i.id])
    .map(({ id, type }) => ({ id, type, cx: placed[id].cx }));
  for (const item of items) {
    if (placed[item.id]) continue;
    placed[item.id] = { ...autoPlacement(item, laidOut), z: 0 };
    laidOut.push({ id: item.id, type: item.type, cx: placed[item.id].cx });
    const depth = depthOf(item.type);
    let at = stack.length;
    for (let i = 0; i < stack.length; i++) {
      if (depthOf(typeById.get(stack[i]) ?? '') > depth) {
        at = i;
        break;
      }
    }
    stack.splice(at, 0, item.id);
  }

  const next: BoardLayout = {};
  stack.forEach((id, z) => {
    next[id] = { ...placed[id], z };
  });
  return next;
}

/**
 * Where a garment's centre has to be for all of it to lie on the board, moving it as
 * little as possible. Its height comes from the photo (height / width), which the
 * automatic placement does not know; a garment larger than the board is centred.
 */
export function fitOnBoard(
  placement: Pick<BoardPlacement, 'cx' | 'cy' | 'w'>,
  photoAspect: number
): { cx: number; cy: number } {
  const halfWidth = placement.w / 2;
  const halfHeight = (placement.w * photoAspect * BOARD_ASPECT) / 2;
  return { cx: fitCentre(placement.cx, halfWidth), cy: fitCentre(placement.cy, halfHeight) };
}

export function movePlacement(
  layout: BoardLayout,
  itemId: string,
  change: Partial<Omit<BoardPlacement, 'z'>>
): BoardLayout {
  const current = layout[itemId];
  if (!current) return layout;
  const next = {
    cx: clamp(change.cx ?? current.cx, 0, 1),
    cy: clamp(change.cy ?? current.cy, 0, 1),
    w: clamp(change.w ?? current.w, MIN_PLACEMENT_WIDTH, MAX_PLACEMENT_WIDTH),
  };
  if (next.cx === current.cx && next.cy === current.cy && next.w === current.w) return layout;
  return { ...layout, [itemId]: { ...current, ...next } };
}

/** Moves a garment one step towards the front (+1) or the back (-1). */
export function restack(layout: BoardLayout, itemId: string, direction: 1 | -1): BoardLayout {
  if (!layout[itemId]) return layout;
  const ids = Object.keys(layout).sort((a, b) => layout[a].z - layout[b].z);
  const from = ids.indexOf(itemId);
  const to = from + direction;
  if (to < 0 || to >= ids.length) return layout;
  [ids[from], ids[to]] = [ids[to], ids[from]];
  const next: BoardLayout = {};
  ids.forEach((id, z) => {
    next[id] = { ...layout[id], z };
  });
  return next;
}

export function isFront(layout: BoardLayout, itemId: string): boolean {
  const z = layout[itemId]?.z;
  return z !== undefined && Object.values(layout).every((p) => p.z <= z);
}

export function isBack(layout: BoardLayout, itemId: string): boolean {
  const z = layout[itemId]?.z;
  return z !== undefined && Object.values(layout).every((p) => p.z >= z);
}

/** Keeps only well-formed placements, e.g. from a draft saved by an older version. */
export function sanitizeLayout(raw: unknown): BoardLayout {
  if (!raw || typeof raw !== 'object') return {};
  const out: BoardLayout = {};
  for (const [id, value] of Object.entries(raw as Record<string, unknown>)) {
    if (!value || typeof value !== 'object') continue;
    const { cx, cy, w, z } = value as Record<string, unknown>;
    if ([cx, cy, w, z].every((n) => typeof n === 'number' && Number.isFinite(n))) {
      out[id] = {
        cx: clamp(cx as number, 0, 1),
        cy: clamp(cy as number, 0, 1),
        w: clamp(w as number, MIN_PLACEMENT_WIDTH, MAX_PLACEMENT_WIDTH),
        z: z as number,
      };
    }
  }
  return normalizeZ(out);
}

/** The saved layout of an outfit's items; items saved before the board existed are left out. */
export function layoutFromOutfitItems(
  items: Array<{ id: string; board?: BoardPlacement | null }>
): BoardLayout {
  const raw: Record<string, BoardPlacement> = {};
  for (const item of items) {
    if (item.board) raw[item.id] = item.board;
  }
  return sanitizeLayout(raw);
}
