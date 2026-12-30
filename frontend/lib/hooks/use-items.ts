'use client';

import { useEffect, useRef, useState } from 'react';
import { useQueries, useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import {
  api,
  API_BASE_PATH,
  getAccessToken,
  ApiError,
  type ApiErrorParams,
  NetworkError,
  apiErrorFromBody,
  networkErrorNow,
} from '@/lib/api';
import { networkErrorCode } from '@/lib/errors';
import { useSetTokenIfAvailable, applySessionToken } from '@/lib/hooks/use-session-token';
import {
  Item,
  ItemListResponse,
  ItemFilter,
  WashHistoryEntry,
  ItemImage,
  RemoveBackgroundQueuedResponse,
  TaggingProgress,
} from '@/lib/types';
import { applyItemEdits, type ItemEdits } from '@/lib/tag-edits';
import { chunkArray } from '@/lib/utils';
import { enqueueFiles } from '@/lib/upload-queue';
import { startDrain } from '@/lib/upload-manager';
import { queryKeys } from '@/lib/hooks/query-keys';
import {
  invalidateDeletedItemCaches,
  invalidateItemCaches,
  invalidateItemListCaches,
  invalidateItemWearCaches,
  invalidateItemPhotoViews,
  invalidatePrimaryImageQueries,
} from '@/lib/hooks/cache-invalidation';
import { processingPollInterval } from '@/lib/hooks/query-timing';
import { DEFAULT_PAGE_SIZE } from '@/lib/pagination';
import { BulkBatchResponse, drainCursor, mergeBulkBatches } from '@/lib/bulk-batches';
import { fetchBulkUploadLimit } from '@/lib/hooks/use-features';
import { packUnits, toUnits } from '@/lib/upload-units';

// Capped at the server's max_bulk_upload_count from /health/features, because a
// chunk over that limit fails as a whole with a 400.
const BULK_UPLOAD_CHUNK_SIZE = 20;

function itemListQuery(filters: ItemFilter, page: number, pageSize: number) {
  return {
    queryKey: queryKeys.items.list(filters, page, pageSize),
    queryFn: async () => {
      const params: Record<string, string> = {
        page: String(page),
        page_size: String(pageSize),
      };
      for (const [key, value] of Object.entries(filters)) {
        if (value === undefined || value === null || value === '' || (Array.isArray(value) && !value.length)) continue;
        params[key] = Array.isArray(value) ? value.join(',') : String(value);
      }

      return api.get<ItemListResponse>('/items', { params });
    },
    refetchInterval: (query: { state: { data: ItemListResponse | undefined } }) =>
      processingPollInterval(!!query.state.data?.items?.some((item) => item.status === 'processing')),
    // Tagging runs server-side in the worker, so it keeps going while the tab is
    // hidden. Without this the polling stops and the UI looks frozen, which reads
    // as "analysis stopped when I switched tabs".
    refetchIntervalInBackground: true,
  };
}

export function useItems(filters: ItemFilter = {}, page = 1, pageSize = DEFAULT_PAGE_SIZE) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    ...itemListQuery(filters, page, pageSize),
    enabled: status !== 'loading',
  });
}

// Each page stays its own queryKeys.items.list entry, so the optimistic list updaters keep
// working and a cached page shows at once instead of being copied into component state.
export function useItemPages(filters: ItemFilter, pageCount: number, pageSize = DEFAULT_PAGE_SIZE) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQueries({
    queries: Array.from({ length: pageCount }, (_, index) => ({
      ...itemListQuery(filters, index + 1, pageSize),
      enabled: status !== 'loading',
    })),
    combine: (results) => {
      const seen = new Set<string>();
      const items: Item[] = [];
      for (const result of results) {
        for (const item of result.data?.items ?? []) {
          if (seen.has(item.id)) continue;
          seen.add(item.id);
          items.push(item);
        }
      }
      const loaded = results.filter((result) => result.data);
      return {
        items,
        total: results[0]?.data?.total ?? 0,
        hasMore: loaded[loaded.length - 1]?.data?.has_more ?? false,
        isLoading: results[0]?.isLoading ?? false,
        isFetching: results.some((result) => result.isFetching),
      };
    },
  });
}

export function usePhotoJobRefresh(items: Item[] | undefined) {
  const queryClient = useQueryClient();
  const runningPhotoJobs = useRef(new Set<string>());

  useEffect(() => {
    if (!items) return;
    const finished = items.some(
      (item) => item.status !== 'processing' && runningPhotoJobs.current.has(item.id)
    );
    runningPhotoJobs.current = new Set(
      items.filter((item) => item.status === 'processing' && item.processing_kind).map((item) => item.id)
    );
    if (finished) invalidateItemPhotoViews(queryClient);
  }, [items, queryClient]);
}

export function useTaggingProgress() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.taggingProgress,
    queryFn: () => api.get<TaggingProgress>('/items/tagging-progress'),
    enabled: status !== 'loading',
    refetchInterval: (query) => {
      const data = query.state.data as TaggingProgress | undefined;
      return processingPollInterval(!!data && data.processing > 0);
    },
    refetchIntervalInBackground: true,
  });
}

export function useItem(itemId: string) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.item(itemId),
    queryFn: () => api.get<Item>(`/items/${itemId}`),
    enabled: !!itemId && status !== 'loading',
    refetchInterval: (query) =>
      query.state.data?.status === 'processing' ? processingPollInterval(true) : false,
  });
}

export function useCreateItem() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (formData: FormData) => {
      const token = session?.accessToken || getAccessToken();
      const headers: Record<string, string> = {};
      if (token) {
        headers['Authorization'] = `Bearer ${token}`;
      }

      let response: Response;
      try {
        // Use the Next.js proxy path for client-side requests
        response = await fetch(`${API_BASE_PATH}/items`, {
          method: 'POST',
          body: formData,
          credentials: 'include',
          headers,
        });
      } catch {
        throw networkErrorNow();
      }

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw apiErrorFromBody(response.status, data);
      }

      return response.json();
    },
    onSuccess: () => {
      invalidateItemListCaches(queryClient);
    },
  });
}

export function useUpdateItem() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: async ({ id, data }: { id: string; data: ItemEdits }) => {
      applySessionToken(session);
      return api.patch<Item>(`/items/${id}`, data);
    },
    onMutate: async ({ id, data }) => {
      await queryClient.cancelQueries({ queryKey: queryKeys.items.all });
      await queryClient.cancelQueries({ queryKey: queryKeys.item(id) });

      const previousListData = queryClient.getQueriesData({ queryKey: queryKeys.items.all });
      const previousItemData = queryClient.getQueryData<Item>(queryKeys.item(id));

      queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
        if (!old) return old;
        return {
          ...old,
          items: old.items.map((item) => (item.id === id ? applyItemEdits(item, data) : item)),
        };
      });

      if (previousItemData) {
        queryClient.setQueryData<Item>(queryKeys.item(id), applyItemEdits(previousItemData, data));
      }

      return { previousListData, previousItemData };
    },
    onError: (_err, variables, context) => {
      if (context?.previousListData) {
        context.previousListData.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
      if (context?.previousItemData) {
        queryClient.setQueryData(queryKeys.item(variables.id), context.previousItemData);
      }
    },
    onSuccess: (updatedItem, variables) => {
      // Use the server's authoritative copy (server-derived fields like updated_at)
      // rather than the optimistic merge, since the response is already in hand.
      queryClient.setQueryData(queryKeys.item(variables.id), updatedItem);
      queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
        if (!old) return old;
        return {
          ...old,
          items: old.items.map((item) => (item.id === variables.id ? updatedItem : item)),
        };
      });
    },
    onSettled: (_data, _error, variables) => {
      invalidateItemCaches(queryClient, variables.id);
    },
  });
}

export function useRemoveBackground() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ id, bg_color }: { id: string; bg_color?: string }) => {
      applySessionToken(session);
      return api.post<RemoveBackgroundQueuedResponse>(`/items/${id}/remove-background`, {
        bg_color: bg_color ?? '#FFFFFF',
      });
    },
    // The photo only changes when the image worker finishes; the caller refreshes image queries then.
    onSuccess: (_, { id }) => {
      const markQueued = (item: Item): Item =>
        item.id === id
          ? { ...item, status: 'processing', processing_kind: 'background_removal' }
          : item;
      queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) =>
        old?.items ? { ...old, items: old.items.map(markQueued) } : old
      );
      queryClient.setQueryData<Item>(queryKeys.item(id), (old) => old && markQueued(old));
      invalidateItemCaches(queryClient, id);
    },
  });
}

export function useRestoreOriginal() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (id: string) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${id}/restore-original`);
    },
    onSuccess: (_, id) => {
      invalidatePrimaryImageQueries(queryClient, id);
    },
  });
}

export function useReplaceItemImage() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ itemId, file }: { itemId: string; file: File }) => {
      const token = session?.accessToken || getAccessToken();
      const formData = new FormData();
      formData.append('image', file);

      const headers: Record<string, string> = {};
      if (token) {
        headers['Authorization'] = `Bearer ${token}`;
      }

      const response = await fetch(`${API_BASE_PATH}/items/${itemId}/image`, {
        method: 'PUT',
        body: formData,
        credentials: 'include',
        headers,
      }).catch(() => {
        throw networkErrorNow();
      });

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw apiErrorFromBody(response.status, data);
      }

      return response.json() as Promise<Item>;
    },
    onSuccess: (_, variables) => {
      invalidatePrimaryImageQueries(queryClient, variables.itemId);
    },
  });
}

export function useDeleteItem() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (id: string) => {
      applySessionToken(session);
      return api.delete(`/items/${id}`);
    },
    onMutate: async (deletedId) => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: queryKeys.items.all });

      // Snapshot previous value
      const previousData = queryClient.getQueriesData({ queryKey: queryKeys.items.all });

      // Optimistically remove from all item queries
      queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
        if (!old) return old;
        return {
          ...old,
          items: old.items.filter((item) => item.id !== deletedId),
          total: old.total - 1,
        };
      });

      return { previousData };
    },
    onError: (_err, _id, context) => {
      // Rollback on error
      if (context?.previousData) {
        context.previousData.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
    },
    onSettled: () => {
      invalidateDeletedItemCaches(queryClient);
    },
  });
}

export function useArchiveItem() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ id, reason }: { id: string; reason?: string }) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${id}/archive`, { reason });
    },
    onSuccess: (_, { id }) => {
      invalidateItemCaches(queryClient, id);
    },
  });
}

export function useLogWear() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({
      id,
      worn_at,
      occasion,
    }: {
      id: string;
      worn_at?: string;
      occasion?: string;
    }) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${id}/wear`, { worn_at, occasion });
    },
    onSuccess: (_, variables) => {
      invalidateItemWearCaches(queryClient, variables.id);
    },
  });
}

export function useLogWash() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({
      id,
      washed_at,
      method,
      notes,
    }: {
      id: string;
      washed_at?: string;
      method?: string;
      notes?: string;
    }) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${id}/wash`, { washed_at, method, notes });
    },
    onSuccess: (_, variables) => {
      invalidateItemCaches(queryClient, variables.id);
      queryClient.invalidateQueries({ queryKey: queryKeys.washHistory(variables.id) });
    },
  });
}

export function useWashHistory(itemId: string) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.washHistory(itemId),
    queryFn: () => api.get<WashHistoryEntry[]>(`/items/${itemId}/wash-history`),
    enabled: !!itemId && status !== 'loading',
  });
}

export interface WearStats {
  total_wears: number;
  days_since_last_worn: number | null;
  average_wears_per_month: number;
  wear_by_month: Record<string, number>;
  wear_by_day_of_week: Record<string, number>;
  most_common_occasion: string | null;
}

export function useItemWearStats(itemId: string) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.wearStats.item(itemId),
    queryFn: () => api.get<WearStats>(`/items/${itemId}/wear-stats`),
    enabled: !!itemId && status !== 'loading',
  });
}

export interface WearHistoryEntry {
  id: string;
  worn_at: string;
  occasion?: string;
  notes?: string;
  outfit?: {
    id: string;
    occasion: string;
    items: Array<{
      id: string;
      type: string;
      name?: string;
      thumbnail_url?: string;
    }>;
  };
}

export function useItemWearHistory(itemId: string, limit = 10) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.wearHistory.list(itemId, limit),
    queryFn: () => api.get<WearHistoryEntry[]>(`/items/${itemId}/history?limit=${limit}`),
    enabled: !!itemId && status !== 'loading',
  });
}

export function useAddItemImage() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ itemId, file }: { itemId: string; file: File }) => {
      const token = session?.accessToken || getAccessToken();
      const formData = new FormData();
      formData.append('image', file);

      const headers: Record<string, string> = {};
      if (token) {
        headers['Authorization'] = `Bearer ${token}`;
      }

      const response = await fetch(`${API_BASE_PATH}/items/${itemId}/images`, {
        method: 'POST',
        body: formData,
        credentials: 'include',
        headers,
      }).catch(() => {
        throw networkErrorNow();
      });

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw apiErrorFromBody(response.status, data);
      }

      return response.json() as Promise<ItemImage>;
    },
    onSuccess: (_, variables) => {
      invalidateItemCaches(queryClient, variables.itemId);
    },
  });
}

export function useDeleteItemImage() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ itemId, imageId }: { itemId: string; imageId: string }) => {
      applySessionToken(session);
      return api.delete(`/items/${itemId}/images/${imageId}`);
    },
    onSuccess: (_, variables) => {
      invalidateItemCaches(queryClient, variables.itemId);
    },
  });
}

export function useSetPrimaryImage() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ itemId, imageId }: { itemId: string; imageId: string }) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${itemId}/images/${imageId}/set-primary`);
    },
    onSuccess: (_, variables) => {
      invalidatePrimaryImageQueries(queryClient, variables.itemId);
    },
  });
}

export function useRotateImage() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({
      id,
      direction,
    }: {
      id: string;
      direction: 'cw' | 'ccw';
    }) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${id}/rotate?direction=${direction}`);
    },
    onSuccess: (_, variables) => {
      invalidatePrimaryImageQueries(queryClient, variables.id);
    },
  });
}

export function useItemTypes() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.itemTypes,
    queryFn: () => api.get<Array<{ type: string; count: number }>>('/items/types'),
    enabled: status !== 'loading',
  });
}

export function useColorDistribution() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.colorDistribution,
    queryFn: () => api.get<Array<{ color: string; count: number }>>('/items/colors'),
    enabled: status !== 'loading',
  });
}

export function useReanalyzeItem() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    // A plain id keeps the AI's answers for anything already set; with replace, the AI redoes its
    // own earlier answers and only what a person edited is kept.
    mutationFn: async (target: string | { id: string; replace?: boolean }) => {
      const { id, replace } = typeof target === 'string' ? { id: target, replace: false } : target;
      applySessionToken(session);
      return api.post<{ job_id?: string; status: string; retry_after_seconds?: number }>(
        `/items/${id}/analyze${replace ? '?replace=true' : ''}`
      );
    },
    onSuccess: (_, target) => {
      invalidateItemCaches(queryClient, typeof target === 'string' ? target : target.id);
    },
  });
}

export function useCancelAnalysis() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (id: string) => {
      applySessionToken(session);
      return api.post<Item>(`/items/${id}/cancel-analysis`);
    },
    onSuccess: (_, id) => {
      invalidateItemCaches(queryClient, id);
    },
  });
}

export type BulkUploadErrorCode =
  | 'too_large'
  | 'group_too_large'
  | 'unsupported_format'
  | 'duplicate'
  | 'main_photo_duplicate'
  | 'invalid_image'
  | 'processing_failed';

// Set client-side when a whole request failed, so the dialog can translate it by code.
export interface BulkUploadFailure {
  code: string | null;
  params?: ApiErrorParams;
}

export interface BulkUploadResult {
  filename: string;
  success: boolean;
  item?: Item;
  error?: string;
  failure?: BulkUploadFailure;
  error_code?: BulkUploadErrorCode | null;
  duplicate?: boolean;
  existing_item_id?: string;
}

export interface BulkUploadResponse {
  total: number;
  successful: number;
  failed: number;
  results: BulkUploadResult[];
}

export interface BulkDeleteResponse extends BulkBatchResponse {
  deleted: number;
  failed: number;
}

export type BulkItemFilters = Omit<ItemFilter, 'sort_by' | 'sort_order' | 'ids'>;

export interface BulkOperationParams {
  // Either provide explicit item_ids, or use select_all with excluded_ids
  item_ids?: string[];
  select_all?: boolean;
  excluded_ids?: string[];
  // Filters to apply when using select_all (to match the current view)
  filters?: BulkItemFilters;
}

function limitParam(params: Record<string, unknown>): number | null {
  const { limit } = params;
  return typeof limit === 'number' && Number.isFinite(limit) ? limit : null;
}

// The server's max_bulk_action_count is admin-tunable on a self-hosted install
// and is not exposed to the client, so it is learned from the first rejection
// and cached, the same way the upload queue learns max_bulk_upload_count.
let learnedBulkActionLimit: number | null = null;

function bulkActionLimitFrom(error: unknown): number | null {
  if (!(error instanceof ApiError) || error.code !== 'BULK_ACTION_LIMIT_EXCEEDED') return null;
  return limitParam(error.params);
}

async function drainIdList<T extends BulkBatchResponse>(
  path: string,
  params: BulkOperationParams,
  ids: string[],
  sumKeys: (keyof T)[]
): Promise<T> {
  const chunks = learnedBulkActionLimit ? chunkArray(ids, learnedBulkActionLimit) : [ids];
  const results: T[] = [];

  for (const chunk of chunks) {
    try {
      results.push(await api.post<T>(path, { ...params, item_ids: chunk }));
    } catch (error) {
      const limit = bulkActionLimitFrom(error);
      if (limit === null || limit >= chunk.length) throw error;
      learnedBulkActionLimit = limit;
      results.push(await drainIdList<T>(path, params, chunk, sumKeys));
    }
  }

  return results.reduce((acc, result) => mergeBulkBatches(acc, result, sumKeys));
}

export async function drainBulkAction<T extends BulkBatchResponse>(
  path: string,
  params: BulkOperationParams,
  sumKeys: (keyof T)[]
): Promise<T> {
  if (params.item_ids?.length) {
    return drainIdList<T>(path, params, params.item_ids, sumKeys);
  }
  return drainCursor<T>(path, params, sumKeys);
}

export function useBulkDeleteItems() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (params: BulkOperationParams) => {
      applySessionToken(session);
      return drainBulkAction<BulkDeleteResponse>('/items/bulk/delete', params, [
        'deleted',
        'failed',
      ]);
    },
    onMutate: async (params) => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: queryKeys.items.all });

      // Snapshot previous value
      const previousData = queryClient.getQueriesData({ queryKey: queryKeys.items.all });

      // Optimistically update UI
      if (params.select_all) {
        // If select_all, remove all items except excluded ones
        const excludedSet = new Set(params.excluded_ids || []);
        queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
          if (!old) return old;
          return {
            ...old,
            items: old.items.filter((item) => excludedSet.has(item.id)),
            total: excludedSet.size,
          };
        });
      } else if (params.item_ids) {
        // Remove specific items
        const deletedSet = new Set(params.item_ids);
        queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
          if (!old) return old;
          return {
            ...old,
            items: old.items.filter((item) => !deletedSet.has(item.id)),
            total: old.total - params.item_ids!.length,
          };
        });
      }

      return { previousData };
    },
    onError: (_err, _params, context) => {
      // Rollback on error
      if (context?.previousData) {
        context.previousData.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
    },
    onSettled: () => {
      invalidateDeletedItemCaches(queryClient);
    },
  });
}

export interface BulkAnalyzeResponse extends BulkBatchResponse {
  queued: number;
  failed: number;
  skipped: number;
  cooldown: number;
  retry_after_seconds: number | null;
}

export function useBulkReanalyzeItems() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (params: BulkOperationParams) => {
      applySessionToken(session);
      const result = await drainBulkAction<BulkAnalyzeResponse>('/items/bulk/analyze', params, [
        'queued',
        'failed',
        'skipped',
        'cooldown',
      ]);
      // retry_after_seconds is a wait, not a tally: summing batches would tell
      // the user to wait far longer than any single item actually needs.
      return result;
    },
    onMutate: async (params) => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: queryKeys.items.all });

      // Snapshot previous value
      const previousData = queryClient.getQueriesData({ queryKey: queryKeys.items.all });

      // Optimistically set items to processing status
      if (params.select_all) {
        const excludedSet = new Set(params.excluded_ids || []);
        queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
          if (!old) return old;
          return {
            ...old,
            items: old.items.map((item) =>
              !excludedSet.has(item.id)
                ? { ...item, status: 'processing' as const, ai_started_at: null }
                : item
            ),
          };
        });
      } else if (params.item_ids) {
        const itemIdSet = new Set(params.item_ids);
        queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
          if (!old) return old;
          return {
            ...old,
            items: old.items.map((item) =>
              itemIdSet.has(item.id)
                ? { ...item, status: 'processing' as const, ai_started_at: null }
                : item
            ),
          };
        });
      }

      return { previousData };
    },
    onError: (_err, _params, context) => {
      // Rollback on error
      if (context?.previousData) {
        context.previousData.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
    },
    onSettled: () => {
      invalidateItemListCaches(queryClient);
    },
  });
}

export interface BulkCancelAnalysisResponse extends BulkBatchResponse {
  cancelled: number;
  skipped: number;
}

export function useBulkCancelAnalysis() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (params: BulkOperationParams) => {
      applySessionToken(session);
      return drainBulkAction<BulkCancelAnalysisResponse>(
        '/items/bulk/cancel-analysis',
        params,
        ['cancelled', 'skipped']
      );
    },
    onSettled: () => {
      invalidateItemListCaches(queryClient);
      queryClient.invalidateQueries({ queryKey: queryKeys.taggingProgress });
    },
  });
}

export interface BulkRotateResponse extends BulkBatchResponse {
  queued: number;
  failed: number;
  skipped: number;
}

export function useBulkRotateItems() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (params: BulkOperationParams & { direction: 'cw' | 'ccw' }) => {
      applySessionToken(session);
      return drainBulkAction<BulkRotateResponse>('/items/bulk/rotate', params, [
        'queued',
        'failed',
        'skipped',
      ]);
    },
    onMutate: async (params) => {
      await queryClient.cancelQueries({ queryKey: queryKeys.items.all });
      const previousData = queryClient.getQueriesData({ queryKey: queryKeys.items.all });

      const shouldMark = params.select_all
        ? (id: string) => !new Set(params.excluded_ids || []).has(id)
        : (id: string) => new Set(params.item_ids || []).has(id);

      queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
        if (!old) return old;
        return {
          ...old,
          items: old.items.map((item) =>
            shouldMark(item.id)
              ? {
                  ...item,
                  status: 'processing' as const,
                  processing_kind: 'rotate' as const,
                  ai_started_at: null,
                }
              : item
          ),
        };
      });

      return { previousData };
    },
    onError: (_err, _params, context) => {
      if (context?.previousData) {
        context.previousData.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
    },
    onSettled: () => {
      invalidateItemListCaches(queryClient);
    },
  });
}

export interface BulkRemoveBackgroundResponse extends BulkBatchResponse {
  queued: number;
  failed: number;
  skipped: number;
  already_done: number;
}

export function useBulkRemoveBackgroundItems() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (params: BulkOperationParams & { bg_color?: string }) => {
      applySessionToken(session);
      return drainBulkAction<BulkRemoveBackgroundResponse>(
        '/items/bulk/remove-background',
        params,
        ['queued', 'failed', 'skipped', 'already_done']
      );
    },
    onMutate: async (params) => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: queryKeys.items.all });

      // Snapshot previous value
      const previousData = queryClient.getQueriesData({ queryKey: queryKeys.items.all });

      // Optimistically set items to processing status, mirroring useBulkReanalyzeItems
      if (params.select_all) {
        const excludedSet = new Set(params.excluded_ids || []);
        queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
          if (!old) return old;
          return {
            ...old,
            items: old.items.map((item) =>
              !excludedSet.has(item.id)
                ? {
                    ...item,
                    status: 'processing' as const,
                    processing_kind: 'background_removal' as const,
                  }
                : item
            ),
          };
        });
      } else if (params.item_ids) {
        const itemIdSet = new Set(params.item_ids);
        queryClient.setQueriesData({ queryKey: queryKeys.items.all }, (old: ItemListResponse | undefined) => {
          if (!old) return old;
          return {
            ...old,
            items: old.items.map((item) =>
              itemIdSet.has(item.id)
                ? {
                    ...item,
                    status: 'processing' as const,
                    processing_kind: 'background_removal' as const,
                  }
                : item
            ),
          };
        });
      }

      return { previousData };
    },
    onError: (_err, _params, context) => {
      // Rollback on error
      if (context?.previousData) {
        context.previousData.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
    },
    onSettled: () => {
      invalidateItemListCaches(queryClient);
    },
  });
}

function uploadBulkItemsChunk(
  files: File[],
  skipAi: boolean,
  token: string | null | undefined,
  onProgress: (percent: number) => void,
  groupKeys: (string | undefined)[]
): Promise<BulkUploadResponse> {
  const formData = new FormData();
  files.forEach((file) => {
    formData.append('images', file);
  });
  formData.append('skip_ai', String(skipAi));
  if (groupKeys.some(Boolean)) {
    files.forEach((_, index) => formData.append('group_keys', groupKeys[index] ?? ''));
  }

  return new Promise<BulkUploadResponse>((resolve, reject) => {
    const xhr = new XMLHttpRequest();

    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    });

    xhr.addEventListener('load', () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const response = JSON.parse(xhr.responseText) as BulkUploadResponse;
          resolve(response);
        } catch {
          reject(apiErrorFromBody(xhr.status, {}));
        }
      } else {
        let errorData: unknown = {};
        try {
          errorData = JSON.parse(xhr.responseText);
        } catch {
          errorData = {};
        }
        reject(apiErrorFromBody(xhr.status, errorData));
      }
    });

    xhr.addEventListener('error', () => reject(networkErrorNow()));
    xhr.addEventListener('abort', () => reject(new NetworkError('unreachable')));

    xhr.open('POST', `${API_BASE_PATH}/items/bulk`);
    xhr.withCredentials = true;
    if (token) {
      xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    }
    xhr.send(formData);
  });
}

// The fallback when /health/features does not report the limit.
export function bulkUploadLimitFromBody(body: unknown): number | null {
  if (!body || typeof body !== 'object') return null;
  const { error_code: code, params } = body as { error_code?: unknown; params?: unknown };
  if (code !== 'BULK_LIMIT_EXCEEDED' || !params || typeof params !== 'object') return null;
  return limitParam(params as Record<string, unknown>);
}

function uploadUnits(files: File[], groupKeys: (string | undefined)[]) {
  const entries = files.map((file, index) => ({ file, groupKey: groupKeys[index] }));
  return toUnits(entries, (entry) => entry.groupKey);
}

// Same server-side cap upload-manager.ts's durable path works around: a
// chunk sized for the default 20 gets the whole request rejected (not just
// the excess files) on an instance where an admin lowered
// MAX_BULK_UPLOAD_COUNT. Split and retry within the limit the server just
// reported instead of failing every file in the chunk.
export async function uploadFilesWithinServerLimit(
  files: File[],
  skipAi: boolean,
  token: string | null | undefined,
  onProgress: (percent: number) => void,
  // Same order as files. Files sharing a key are photos of one item, and stay in one request.
  groupKeys: (string | undefined)[] = []
): Promise<BulkUploadResponse> {
  try {
    return await uploadBulkItemsChunk(files, skipAi, token, onProgress, groupKeys);
  } catch (error) {
    const limit =
      error instanceof ApiError && error.code === 'BULK_LIMIT_EXCEEDED'
        ? limitParam(error.params)
        : null;
    const units = uploadUnits(files, groupKeys);
    if (limit && limit > 0 && limit < files.length && units.length > 1) {
      const responses: BulkUploadResponse[] = [];
      for (const part of packUnits(units, { maxFiles: limit })) {
        responses.push(
          await uploadFilesWithinServerLimit(
            part.map((entry) => entry.file),
            skipAi,
            token,
            onProgress,
            part.map((entry) => entry.groupKey)
          )
        );
      }
      return mergeBulkUploadResponses(responses);
    }
    throw error;
  }
}

export function mergeBulkUploadResponses(responses: BulkUploadResponse[]): BulkUploadResponse {
  return responses.reduce<BulkUploadResponse>(
    (acc, response) => ({
      total: acc.total + response.total,
      successful: acc.successful + response.successful,
      failed: acc.failed + response.failed,
      results: [...acc.results, ...response.results],
    }),
    { total: 0, successful: 0, failed: 0, results: [] }
  );
}

export function tagProcessingLabel(
  item: Pick<Item, 'ai_started_at' | 'processing_kind'>
): 'queued' | 'analyzing' | 'removing_background' | 'rotating' {
  if (item.processing_kind === 'background_removal') {
    return 'removing_background';
  }
  if (item.processing_kind === 'rotate') {
    return 'rotating';
  }
  return item.ai_started_at ? 'analyzing' : 'queued';
}

export function formatAnalyzingElapsed(aiStartedAt: string, now: number = Date.now()): string {
  const elapsedSeconds = Math.max(0, Math.floor((now - new Date(aiStartedAt).getTime()) / 1000));
  if (elapsedSeconds < 60) {
    return `${elapsedSeconds}s`;
  }
  const minutes = Math.floor(elapsedSeconds / 60);
  const seconds = elapsedSeconds % 60;
  return `${minutes}m ${seconds}s`;
}

export function formatDurationSeconds(seconds: number | null | undefined): string | null {
  if (seconds === null || seconds === undefined) {
    return null;
  }
  const whole = Math.max(0, Math.round(seconds));
  if (whole < 60) {
    return `${whole}s`;
  }
  return `${Math.floor(whole / 60)}m ${whole % 60}s`;
}

export interface QueueSummary {
  batchTotal: number;
  batchDone: number;
  batchFailed: number;
  remaining: number;
  percentComplete: number;
}

export function deriveQueueSummary(progress?: TaggingProgress): QueueSummary {
  const batchTotal = progress?.batch_total ?? 0;
  const batchDone = progress?.batch_completed ?? 0;
  const batchFailed = progress?.batch_failed ?? 0;
  // Failures count toward the bar but not toward "analyzed", so a run that ends
  // with some errors still fills rather than stalling short of the end.
  const settled = batchDone + batchFailed;
  return {
    batchTotal,
    batchDone,
    batchFailed,
    remaining: progress?.processing ?? 0,
    percentComplete: batchTotal > 0 ? Math.round((settled / batchTotal) * 100) : 0,
  };
}

function failureOf(error: unknown): BulkUploadFailure {
  if (error instanceof ApiError) return { code: error.code, params: error.params };
  if (error instanceof NetworkError) return { code: networkErrorCode(error.kind) };
  return { code: null };
}

function failedChunkResponse(files: File[], error: unknown): BulkUploadResponse {
  const failure = failureOf(error);
  return {
    total: files.length,
    successful: 0,
    failed: files.length,
    results: files.map((file) => ({
      filename: file.name,
      success: false,
      failure,
    })),
  };
}

export interface BulkStageResult {
  // Count of files durably staged in the upload queue - already committed
  // to IndexedDB and safe to close the tab on, even though the actual
  // upload is still running in the background (see lib/upload-manager.ts).
  staged: number;
  // Real, synchronous upload results for files that couldn't be durably
  // staged (e.g. IndexedDB quota exhaustion) and went through today's
  // direct chunk-upload path instead. Null if every file was staged.
  unprotected: BulkUploadResponse | null;
}

export function useBulkCreateItems() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();
  const [uploadProgress, setUploadProgress] = useState(0);

  const mutation = useMutation({
    mutationFn: async ({
      files,
      skipAi = false,
      groupKeys = [],
    }: {
      files: File[];
      skipAi?: boolean;
      // Same order as files. Files sharing a key are photos of one item, main photo first.
      groupKeys?: (string | undefined)[];
    }): Promise<BulkStageResult> => {
      const { staged, unprotected: unprotectedFiles } = await enqueueFiles(
        files,
        skipAi,
        groupKeys
      );
      if (staged.length > 0) {
        void startDrain();
      }

      let unprotected: BulkUploadResponse | null = null;
      if (unprotectedFiles.length > 0) {
        const token = session?.accessToken || getAccessToken();
        const serverLimit = await fetchBulkUploadLimit(queryClient);
        const chunkSize = Math.min(BULK_UPLOAD_CHUNK_SIZE, serverLimit ?? BULK_UPLOAD_CHUNK_SIZE);
        const unprotectedKeys = unprotectedFiles.map((file) => groupKeys[files.indexOf(file)]);
        const chunks = packUnits(uploadUnits(unprotectedFiles, unprotectedKeys), {
          maxFiles: chunkSize,
        });
        const responses: BulkUploadResponse[] = [];

        for (let i = 0; i < chunks.length; i++) {
          const chunkFiles = chunks[i].map((entry) => entry.file);
          try {
            const response = await uploadFilesWithinServerLimit(
              chunkFiles,
              skipAi,
              token,
              (chunkPercent) => {
                const overall = ((i + chunkPercent / 100) / chunks.length) * 100;
                setUploadProgress(Math.round(overall));
              },
              chunks[i].map((entry) => entry.groupKey)
            );
            responses.push(response);
          } catch (error) {
            responses.push(failedChunkResponse(chunkFiles, error));
          }
          setUploadProgress(Math.round(((i + 1) / chunks.length) * 100));
        }

        unprotected = mergeBulkUploadResponses(responses);
      }

      return { staged: staged.length, unprotected };
    },
    onMutate: () => {
      setUploadProgress(0);
    },
    onSuccess: () => {
      invalidateItemListCaches(queryClient);
    },
    onSettled: () => {
      setUploadProgress(0);
    },
  });

  return {
    ...mutation,
    uploadProgress,
  };
}
