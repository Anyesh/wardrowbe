import type { QueryClient } from '@tanstack/react-query';
import { queryKeys } from '@/lib/hooks/query-keys';

export function invalidateItemCaches(queryClient: QueryClient, itemId: string) {
  queryClient.invalidateQueries({ queryKey: queryKeys.items.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.item(itemId) });
}

export function invalidateItemWearCaches(queryClient: QueryClient, itemId: string) {
  invalidateItemCaches(queryClient, itemId);
  queryClient.invalidateQueries({ queryKey: queryKeys.wearStats.item(itemId) });
  queryClient.invalidateQueries({ queryKey: queryKeys.wearHistory.item(itemId) });
}

// Wearing an outfit bumps the wear count of every item in it, and the client does not always
// hold those ids (feedback only names the outfit), so every item and wear cache goes stale.
export function invalidateEveryItemWearCache(queryClient: QueryClient) {
  queryClient.invalidateQueries({ queryKey: queryKeys.items.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.everyItem });
  queryClient.invalidateQueries({ queryKey: queryKeys.wearStats.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.wearHistory.all });
}

// Every payload that embeds an item photo URL goes stale when a photo changes, because
// the change writes new file names and deletes the old files.
export function invalidateItemPhotoViews(queryClient: QueryClient) {
  queryClient.invalidateQueries({ queryKey: queryKeys.outfits.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.everyOutfit });
  queryClient.invalidateQueries({ queryKey: queryKeys.calendarOutfits.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.pendingOutfits.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.familyOutfits.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.pairings.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.learning.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.analytics.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.wearHistory.all });
}

export function invalidatePrimaryImageQueries(queryClient: QueryClient, itemId: string) {
  invalidateItemCaches(queryClient, itemId);
  invalidateItemPhotoViews(queryClient);
}

export function invalidateOutfitCaches(queryClient: QueryClient, outfitId?: string) {
  queryClient.invalidateQueries({ queryKey: queryKeys.outfits.all });
  if (outfitId !== undefined) {
    queryClient.invalidateQueries({ queryKey: queryKeys.outfit(outfitId) });
  }
  queryClient.invalidateQueries({ queryKey: queryKeys.calendarOutfits.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.pendingOutfits.all });
  queryClient.invalidateQueries({ queryKey: queryKeys.analytics.all });
}
