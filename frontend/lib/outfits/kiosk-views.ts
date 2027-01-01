import type { Outfit } from '@/lib/types';

/** The board, the photo of the look laid out, and the one taken wearing it. */
export type OutfitView = 'board' | 'look' | 'worn';

export interface OutfitPicture {
  view: OutfitView;
  /** Null for the board, which is drawn from the garments. */
  photo: string | null;
}

/** What there is to see of an outfit: always its board, then the photos it has. */
export function outfitPictures(outfit: Outfit): OutfitPicture[] {
  const look = outfit.photo_medium_url ?? outfit.photo_url;
  const worn = outfit.worn_photo_medium_url ?? outfit.worn_photo_url;
  return [
    { view: 'board', photo: null },
    ...(look ? [{ view: 'look' as const, photo: look }] : []),
    ...(worn ? [{ view: 'worn' as const, photo: worn }] : []),
  ];
}
