import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';

import { api, API_BASE_PATH, apiErrorFromBody, getAccessToken, networkErrorNow } from '@/lib/api';
import { useSetTokenIfAvailable } from '@/lib/hooks/use-session-token';
import type { Outfit } from '@/lib/hooks/use-outfits';
import { queryKeys } from '@/lib/hooks/query-keys';
import { invalidateEveryItemWearCache } from '@/lib/hooks/cache-invalidation';
import type { BoardLayout } from '@/lib/studio/board-layout';

export interface StudioCreatePayload {
  items: string[];
  occasion: string;
  name?: string;
  scheduled_for?: string | null;
  mark_worn?: boolean;
  source_item_id?: string | null;
  layout?: BoardLayout;
  seasons?: string[];
}

export function useCreateStudioOutfit() {
  const qc = useQueryClient();
  useSetTokenIfAvailable();
  return useMutation({
    mutationFn: (payload: StudioCreatePayload) =>
      api.post<Outfit>('/outfits/studio', payload),
    // The Studio shows its own message, or the worn-outfit dialog, when saving fails.
    meta: { toastsOwnErrors: true },
    onSuccess: (_, payload) => {
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
      qc.invalidateQueries({ queryKey: queryKeys.analytics.all });
      qc.invalidateQueries({ queryKey: queryKeys.learning.all });
      if (payload.mark_worn) invalidateEveryItemWearCache(qc);
    },
  });
}

export interface WoreInsteadPayload {
  items: string[];
  rating?: number;
  comment?: string;
  scheduled_for?: string | null;
}

export function useCreateWoreInstead(originalOutfitId: string) {
  const qc = useQueryClient();
  useSetTokenIfAvailable();
  return useMutation({
    mutationFn: (payload: WoreInsteadPayload) =>
      api.post<Outfit>(`/outfits/${originalOutfitId}/wore-instead`, payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
      qc.invalidateQueries({ queryKey: queryKeys.outfit(originalOutfitId) });
      qc.invalidateQueries({ queryKey: queryKeys.pendingOutfits.all });
      qc.invalidateQueries({ queryKey: queryKeys.calendarOutfits.all });
      qc.invalidateQueries({ queryKey: queryKeys.learning.all });
      invalidateEveryItemWearCache(qc);
    },
  });
}

export function useCloneToLookbook(sourceOutfitId: string) {
  const qc = useQueryClient();
  useSetTokenIfAvailable();
  return useMutation({
    mutationFn: (payload: { name: string }) =>
      api.post<Outfit>(`/outfits/${sourceOutfitId}/clone-to-lookbook`, payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
    },
  });
}

export function useWearToday(templateId: string) {
  const qc = useQueryClient();
  useSetTokenIfAvailable();
  return useMutation({
    mutationFn: (payload: { scheduled_for?: string | null }) =>
      api.post<Outfit>(`/outfits/${templateId}/wear-today`, payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
      qc.invalidateQueries({ queryKey: queryKeys.calendarOutfits.all });
      invalidateEveryItemWearCache(qc);
    },
  });
}

/** "look": the look laid out, beside the board; "worn": a photo taken wearing it. */
export type OutfitPhotoKind = 'look' | 'worn';

export function useSetOutfitPhoto() {
  const qc = useQueryClient();
  const { data: session } = useSession();
  return useMutation({
    mutationFn: async ({ id, kind, file }: { id: string; kind: OutfitPhotoKind; file: File }) => {
      const token = session?.accessToken || getAccessToken();
      const formData = new FormData();
      formData.append('photo', file);
      const headers: Record<string, string> = {};
      if (token) headers['Authorization'] = `Bearer ${token}`;
      const response = await fetch(`${API_BASE_PATH}/outfits/${id}/photos/${kind}`, {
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
      return response.json() as Promise<Outfit>;
    },
    // Each caller says itself what became of the photo.
    meta: { toastsOwnErrors: true },
    onSuccess: (_, { id }) => {
      qc.invalidateQueries({ queryKey: queryKeys.outfit(id) });
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
    },
  });
}

export function useRemoveOutfitPhoto() {
  const qc = useQueryClient();
  useSetTokenIfAvailable();
  return useMutation({
    mutationFn: ({ id, kind }: { id: string; kind: OutfitPhotoKind }) =>
      api.delete<Outfit>(`/outfits/${id}/photos/${kind}`),
    meta: { toastsOwnErrors: true },
    onSuccess: (_, { id }) => {
      qc.invalidateQueries({ queryKey: queryKeys.outfit(id) });
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
    },
  });
}

export interface PatchOutfitPayload {
  name?: string;
  items?: string[];
  layout?: BoardLayout;
  seasons?: string[];
}

export function usePatchOutfit() {
  const qc = useQueryClient();
  useSetTokenIfAvailable();
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: PatchOutfitPayload }) =>
      api.patch<Outfit>(`/outfits/${id}`, payload),
    meta: { toastsOwnErrors: true },
    onSuccess: (_, { id }) => {
      qc.invalidateQueries({ queryKey: queryKeys.outfit(id) });
      qc.invalidateQueries({ queryKey: queryKeys.outfits.all });
      qc.invalidateQueries({ queryKey: queryKeys.pairings.all });
    },
  });
}
