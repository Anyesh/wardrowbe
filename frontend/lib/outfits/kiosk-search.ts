import { garmentKey } from '@/lib/outfits/kiosk-slots';
import { ALL_SEASON } from '@/lib/studio/seasons';
import type { Outfit, OutfitStatus } from '@/lib/types';

export interface KioskFilters {
  search: string;
  season: string | null;
  occasion: string | null;
}

export const NO_FILTERS: KioskFilters = { search: '', season: null, occasion: null };

export interface SearchableOutfit {
  outfit: Outfit;
  /** Everything the outfit can be found by, already folded. */
  text: string;
}

export interface OutfitLabels {
  title: (outfit: Outfit) => string;
  occasion: (value: string) => string;
  season: (value: string) => string;
  type: (value: string) => string;
  subtype: (value: string) => string;
  color: (value: string) => string;
}

const TURNED_DOWN: readonly OutfitStatus[] = ['rejected', 'skipped'];

/**
 * The outfits as the kiosk lists them: the lookbook first, then those with a date. Wearing an
 * outfit saves a dated copy, so one with a date is left out when its garments are already listed.
 * Dismissed outfits and the AI looks that were not picked are left out.
 */
export function kioskOutfits(outfits: readonly Outfit[]): Outfit[] {
  const kept = outfits.filter((outfit) => !TURNED_DOWN.includes(outfit.status));
  const lookbook = kept.filter((outfit) => !outfit.scheduled_for);
  const seen = new Set(lookbook.map((outfit) => garmentKey(outfit.items)));
  const dated = kept.filter((outfit) => {
    const key = garmentKey(outfit.items);
    if (!outfit.scheduled_for || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return [...lookbook, ...dated];
}

/** Lower case and without accents, so that "eté" typed in a hurry still finds "Été". */
export function foldText(text: string): string {
  return text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

/** Pairs each outfit with the words it can be found by, its garments and their colours included. */
export function indexOutfits(outfits: readonly Outfit[], labels: OutfitLabels): SearchableOutfit[] {
  return outfits.map((outfit) => {
    const words = [
      labels.title(outfit),
      labels.occasion(outfit.occasion),
      ...(outfit.seasons ?? []).map(labels.season),
      ...outfit.items.flatMap((item) => [
        item.name ?? '',
        labels.type(item.type),
        item.subtype ? labels.subtype(item.subtype) : '',
        ...[item.primary_color, ...(item.colors ?? [])].map((color) => (color ? labels.color(color) : '')),
      ]),
    ];
    return { outfit, text: foldText(words.join('\n')) };
  });
}

/** The outfits that contain every typed word and suit the picked season and occasion. */
export function filterOutfits(index: readonly SearchableOutfit[], filters: KioskFilters): Outfit[] {
  const words = foldText(filters.search).split(/\s+/).filter(Boolean);
  return index
    .filter(({ outfit, text }) => {
      if (filters.occasion && outfit.occasion !== filters.occasion) return false;
      if (filters.season) {
        const seasons = outfit.seasons ?? [];
        // An all-season outfit suits every season, as in the outfit list.
        if (!seasons.includes(filters.season) && !seasons.includes(ALL_SEASON)) return false;
      }
      return words.every((word) => text.includes(word));
    })
    .map(({ outfit }) => outfit);
}
