'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { api } from '@/lib/api';
import { invalidatePrimaryImageQueries } from '@/lib/hooks/cache-invalidation';
import { applySessionToken } from '@/lib/hooks/use-session-token';
import type { Item, ItemTags } from '@/lib/types';

export interface LookupCandidate {
  title: string;
  url: string;
  site: string;
  image_url: string;
  thumbnail_url: string;
}

export interface LookupDetails {
  // False when the shop did not let the server read its page.
  page_read: boolean;
  name?: string | null;
  brand?: string | null;
  color?: string | null;
  material?: string | null;
  price?: string | null;
  currency?: string | null;
  description?: string | null;
  image_urls: string[];
}

export type LookupEdits = Partial<
  Record<'name' | 'brand' | 'primary_color' | 'notes' | 'purchase_price', string | null>
> & { tags: Partial<Record<keyof Pick<ItemTags, 'material' | 'source_url'>, string | null>> };

export function useItemLookup(itemId: string) {
  const { data: session } = useSession();
  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: (query?: string) => {
      applySessionToken(session);
      return api.post<{ query: string; candidates: LookupCandidate[] }>(
        `/items/${itemId}/lookup`,
        { query: query || null }
      );
    },
  });
}

export function useLookupDetails(itemId: string) {
  const { data: session } = useSession();
  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: (url: string) => {
      applySessionToken(session);
      return api.post<LookupDetails>(`/items/${itemId}/lookup/details`, { url });
    },
  });
}

export function useApplyLookup(itemId: string) {
  const { data: session } = useSession();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: (data: { image_url: string | null; item: LookupEdits }) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${itemId}/lookup/apply`, data);
    },
    onSuccess: () => invalidatePrimaryImageQueries(queryClient, itemId),
  });
}
