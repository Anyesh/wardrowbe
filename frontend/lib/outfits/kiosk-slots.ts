import { ITEM_ROLE } from '@/lib/generated/garment-vocabulary';
import type { Outfit, OutfitItem } from '@/lib/types';

/** In reading order; nine at most, so that they always fit three by three. */
export const SLOTS = [
  'top',
  'knit',
  'jacket',
  'bottom',
  'onePiece',
  'shoes',
  'bag',
  'hosiery',
  'other',
] as const;
export type Slot = (typeof SLOTS)[number];

/** The garments locked in each slot, by id. */
export type SlotLocks = Partial<Record<Slot, string[]>>;

const SLOT_OF_ROLE: Record<string, Slot> = {
  full_body: 'onePiece',
  suit: 'onePiece',
  base_top: 'top',
  mid_layer: 'knit',
  bottom: 'bottom',
  footwear: 'shoes',
  outer_layer: 'jacket',
  socks: 'hosiery',
  legwear: 'hosiery',
};

// Where the grid is finer than the roles: a sweater has its own place beside the shirt under it.
const SLOT_OF_TYPE: Record<string, Slot> = {
  sweater: 'knit',
  sweatshirt: 'knit',
  bag: 'bag',
};

/** The slot of a garment type; accessories and types not known yet share the last one. */
export function slotOfType(type: string): Slot {
  return SLOT_OF_TYPE[type] ?? SLOT_OF_ROLE[ITEM_ROLE[type]] ?? 'other';
}

/** Every garment the outfit wears in a slot: a t-shirt under a sweater, or two pairs of shoes. */
export function slotItems(outfit: Outfit, slot: Slot): OutfitItem[] {
  return outfit.items.filter((item) => slotOfType(item.type) === slot);
}

export function slotKey(outfit: Outfit, slot: Slot): string {
  return slotItems(outfit, slot)
    .map((item) => item.id)
    .sort()
    .join();
}

/** The outfits that wear every locked garment; one slot's lock can be left out. */
export function matchLocks(outfits: readonly Outfit[], locks: SlotLocks, except?: Slot): Outfit[] {
  const ids = SLOTS.filter((slot) => slot !== except).flatMap((slot) => locks[slot] ?? []);
  return outfits.filter((outfit) => ids.every((id) => outfit.items.some((item) => item.id === id)));
}

/** What the outfits wear in a slot, each different set of garments once, by its key. */
export function slotOptions(outfits: readonly Outfit[], slot: Slot): string[] {
  return Array.from(new Set(outfits.map((outfit) => slotKey(outfit, slot)))).filter(Boolean);
}

/** The outfit with these garments in the slot that keeps most of the current one's others. */
export function closestWith(
  outfits: readonly Outfit[],
  slot: Slot,
  key: string,
  current: Outfit
): Outfit | null {
  const worn = new Set(current.items.map((item) => item.id));
  let best: Outfit | null = null;
  let bestShared = -1;
  for (const outfit of outfits) {
    if (slotKey(outfit, slot) !== key) continue;
    const shared = outfit.items.filter((item) => worn.has(item.id)).length;
    if (shared > bestShared) {
      best = outfit;
      bestShared = shared;
    }
  }
  return best;
}

/** A random outfit other than the current one, or null when there is no other. */
export function shuffle(
  outfits: readonly Outfit[],
  currentId: string | undefined,
  random: () => number = Math.random
): Outfit | null {
  const others = outfits.filter((outfit) => outfit.id !== currentId);
  return others[Math.floor(random() * others.length)] ?? null;
}
