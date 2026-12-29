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

type Garments = Pick<Outfit, 'items'>;

export function garmentKey(items: readonly OutfitItem[]): string {
  return items
    .map((item) => item.id)
    .sort()
    .join();
}

/** Every garment the outfit wears in a slot: a t-shirt under another, or two pairs of shoes. */
export function slotItems(outfit: Garments, slot: Slot): OutfitItem[] {
  return outfit.items.filter((item) => slotOfType(item.type) === slot);
}

/** What the outfits wear in a slot, each different set of garments once, the current one included. */
export function slotOptions(
  outfits: readonly Garments[],
  slot: Slot,
  current: Garments
): OutfitItem[][] {
  const options = new Map<string, OutfitItem[]>();
  for (const outfit of [...outfits, current]) {
    const items = slotItems(outfit, slot);
    const key = garmentKey(items);
    if (key && !options.has(key)) options.set(key, items);
  }
  return Array.from(options.values());
}

/** The garments with those of one slot changed and all the others left as they are. */
export function swapSlot(outfit: Garments, slot: Slot, garments: OutfitItem[]): OutfitItem[] {
  return SLOTS.flatMap((each) => (each === slot ? garments : slotItems(outfit, each)));
}

/** Other garments at random in every slot that is not locked, wherever there is a choice. */
export function shuffleSlots(
  outfits: readonly Garments[],
  current: Garments,
  locked: readonly Slot[],
  random: () => number = Math.random
): OutfitItem[] {
  return SLOTS.flatMap((slot) => {
    const items = slotItems(current, slot);
    if (items.length === 0 || locked.includes(slot)) return items;
    const others = slotOptions(outfits, slot, current).filter(
      (option) => garmentKey(option) !== garmentKey(items)
    );
    return others[Math.floor(random() * others.length)] ?? items;
  });
}

const NEW_MIX = 'new';

/** An outfit not saved yet, for the occasion and seasons of the one it started from. */
export function newMix(base: Outfit, items: readonly OutfitItem[], name: string): Outfit {
  return {
    id: NEW_MIX,
    name,
    occasion: base.occasion,
    seasons: base.seasons,
    season: base.season,
    // Placed for other garments, so the board lays them out afresh.
    items: items.map((item) => ({ ...item, board: null })),
    scheduled_for: null,
    status: 'pending',
    source: 'manual',
    replaces_outfit_id: null,
    cloned_from_outfit_id: null,
    reasoning: null,
    style_notes: null,
    formality: null,
    palette: null,
    notes: null,
    highlights: null,
    weather: null,
    feedback: null,
    family_ratings: null,
    family_rating_average: null,
    family_rating_count: null,
    is_starter_suggestion: false,
    created_at: '',
  };
}

export function isNewMix(outfit: Outfit): boolean {
  return outfit.id === NEW_MIX;
}

/** Whether these same garments were worn together on the day, given as YYYY-MM-DD. */
export function wornOn(history: readonly Outfit[], outfit: Garments, day: string): boolean {
  const key = garmentKey(outfit.items);
  return history.some(
    (other) => other.feedback?.worn_at?.slice(0, 10) === day && garmentKey(other.items) === key
  );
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
