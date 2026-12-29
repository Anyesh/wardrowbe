import type { Outfit, OutfitSource, OutfitStatus } from '@/lib/types';

const UNANSWERED_STATUSES: readonly OutfitStatus[] = ['pending', 'sent', 'viewed'];

// Studio outfits ('manual') keep status pending on purpose: acceptance analytics read status.
export const SUGGESTION_SOURCES: readonly OutfitSource[] = [
  'scheduled',
  'on_demand',
  'pairing',
  'external',
];

export function isOutfitWorn(outfit: Pick<Outfit, 'feedback'>): boolean {
  return !!outfit.feedback?.worn_at && outfit.feedback.actually_worn !== false;
}

export function isUnanswered(outfit: Pick<Outfit, 'status'>): boolean {
  return UNANSWERED_STATUSES.includes(outfit.status);
}

export function awaitsResponse(outfit: Pick<Outfit, 'status' | 'source' | 'feedback'>): boolean {
  return (
    isUnanswered(outfit) && SUGGESTION_SOURCES.includes(outfit.source) && !isOutfitWorn(outfit)
  );
}
