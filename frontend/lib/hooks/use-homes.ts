'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { useTranslations } from 'next-intl';
import { api } from '@/lib/api';
import type { BulkBatchResponse } from '@/lib/bulk-batches';
import { invalidateItemListCaches } from '@/lib/hooks/cache-invalidation';
import { queryKeys } from '@/lib/hooks/query-keys';
import { drainBulkAction, type BulkOperationParams } from '@/lib/hooks/use-items';
import { applySessionToken, useSetTokenIfAvailable } from '@/lib/hooks/use-session-token';

export interface Closet {
  id: string;
  name: string;
  item_count: number;
}

export interface Home {
  id: string;
  // Null until the home every account starts with is given a name.
  name: string | null;
  timezone: string;
  location_lat: string | null;
  location_lon: string | null;
  location_name: string | null;
  is_current: boolean;
  item_count: number;
  closets: Closet[];
}

export interface HomeInput {
  name?: string;
  timezone?: string;
  location_name?: string | null;
  location_lat?: number | null;
  location_lon?: number | null;
}

export function useHomes() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.homes,
    queryFn: () => api.get<Home[]>('/homes'),
    enabled: status !== 'loading',
  });
}

/** Whether there is more than one place to keep an item, so choosing one is worth offering. */
export function hasSeveralPlaces(homes: Home[] | undefined): boolean {
  return !!homes && (homes.length > 1 || homes.some((home) => home.closets.length > 0));
}

export function useHomeName(): (home: Pick<Home, 'name'>) => string {
  const t = useTranslations('homes');
  return (home) => home.name ?? t('defaultName');
}

// Every change answers with the whole list.
function useHomeMutation<T>(request: (variables: T) => Promise<Home[]>) {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: (variables: T) => {
      applySessionToken(session);
      return request(variables);
    },
    onSuccess: (homes) => {
      queryClient.setQueryData(queryKeys.homes, homes);
      // The current home sets the location and timezone of the profile.
      queryClient.invalidateQueries({ queryKey: queryKeys.userProfile });
      queryClient.invalidateQueries({ queryKey: queryKeys.weather });
      queryClient.invalidateQueries({ queryKey: queryKeys.items.all });
      queryClient.invalidateQueries({ queryKey: queryKeys.everyItem });
    },
  });
}

export function useCreateHome() {
  return useHomeMutation((data: HomeInput) => api.post<Home[]>('/homes', data));
}

export function useUpdateHome() {
  return useHomeMutation(({ id, ...data }: HomeInput & { id: string }) =>
    api.patch<Home[]>(`/homes/${id}`, data)
  );
}

export function useSelectHome() {
  return useHomeMutation((id: string) => api.post<Home[]>(`/homes/${id}/select`));
}

export function useDeleteHome() {
  return useHomeMutation(({ id, moveItemsTo }: { id: string; moveItemsTo: string }) =>
    api.delete<Home[]>(`/homes/${id}?move_items_to=${moveItemsTo}`)
  );
}

export function useCreateCloset() {
  return useHomeMutation(({ homeId, name }: { homeId: string; name: string }) =>
    api.post<Home[]>(`/homes/${homeId}/closets`, { name })
  );
}

export function useRenameCloset() {
  return useHomeMutation(
    ({ homeId, closetId, name }: { homeId: string; closetId: string; name: string }) =>
      api.patch<Home[]>(`/homes/${homeId}/closets/${closetId}`, { name })
  );
}

export function useDeleteCloset() {
  return useHomeMutation(({ homeId, closetId }: { homeId: string; closetId: string }) =>
    api.delete<Home[]>(`/homes/${homeId}/closets/${closetId}`)
  );
}

interface BulkMoveResponse extends BulkBatchResponse {
  moved: number;
  failed: number;
}

export function useMoveItems() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: (params: BulkOperationParams & { home_id: string; closet_id: string | null }) => {
      applySessionToken(session);
      return drainBulkAction<BulkMoveResponse>('/items/bulk/move', params, ['moved', 'failed']);
    },
    onSettled: () => {
      invalidateItemListCaches(queryClient);
      queryClient.invalidateQueries({ queryKey: queryKeys.everyItem });
      queryClient.invalidateQueries({ queryKey: queryKeys.homes });
    },
  });
}
