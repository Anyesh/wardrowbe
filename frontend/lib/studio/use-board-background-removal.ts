'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';

import { api, ApiError } from '@/lib/api';
import { invalidatePrimaryImageQueries } from '@/lib/hooks/cache-invalidation';
import { queryKeys } from '@/lib/hooks/query-keys';
import { processingPollInterval } from '@/lib/hooks/query-timing';
import { useFeatures } from '@/lib/hooks/use-features';
import { useRemoveBackground } from '@/lib/hooks/use-items';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';
import type { StudioItem } from '@/lib/studio/editor-state';
import type { Item } from '@/lib/types';

// Photo URLs carry a signature that changes on every response: the path names the photo.
function photoPath(url: string | null | undefined): string | null {
  return url ? url.split('?')[0] : null;
}

interface Removal {
  /** The photo the board shows now; a different one once the server is done. */
  photo: string | null;
  /** Whether the item has been seen processing, so that the next state is the outcome. */
  started: boolean;
  /** How to name the garment in a message, even when the item can no longer be read. */
  label: string;
}

/**
 * Removes the background of a garment on the board with the server's background removal,
 * then hands its new photo to onPhoto. The server writes the photo under new names, so the
 * board must be told; until then the outfit cannot be saved, since an item being processed
 * is not accepted in one.
 */
export function useBoardBackgroundRemoval(
  onPhoto: (item: StudioItem) => void,
  /** The job failed and left the item in error, which an outfit cannot hold. */
  onFailed?: (itemId: string) => void
) {
  const t = useTranslations('outfits.canvas');
  const typeLabel = useTypeLabel();
  const { data: features } = useFeatures();
  const removeBackground = useRemoveBackground();
  const queryClient = useQueryClient();
  const [removals, setRemovals] = useState<Record<string, Removal>>({});
  const ids = Object.keys(removals);

  const results = useQueries({
    queries: ids.map((id) => ({
      queryKey: queryKeys.item(id),
      queryFn: () => api.get<Item>(`/items/${id}`),
      refetchInterval: processingPollInterval(true),
      refetchIntervalInBackground: true,
      meta: { toastsOwnErrors: true },
    })),
  });

  const finish = useCallback((id: string) => {
    setRemovals(({ [id]: _done, ...rest }) => rest);
  }, []);

  const reportPhoto = useRef(onPhoto);
  reportPhoto.current = onPhoto;
  const reportFailure = useRef(onFailed);
  reportFailure.current = onFailed;

  useEffect(() => {
    results.forEach(({ data: item, error }, index) => {
      const id = ids[index];
      // The item is gone: stop waiting for it, so that it does not hold the save. Any other
      // failed poll says nothing about the job, which may still be running.
      if (error instanceof ApiError && error.status === 404 && removals[id]) {
        finish(id);
        toast.error(t('removeBackgroundError', { name: removals[id].label }));
        return;
      }
      const removal = item && removals[item.id];
      if (!item || !removal) return;
      if (item.status === 'processing') {
        if (!removal.started) {
          setRemovals((all) => ({ ...all, [item.id]: { ...removal, started: true } }));
        }
        return;
      }
      // A cached copy from before the request still shows the old photo: wait for news. A job
      // that failed at once is news, even if it was never seen processing.
      if (
        !removal.started &&
        item.status === 'ready' &&
        photoPath(item.image_url) === removal.photo
      ) {
        return;
      }
      finish(item.id);
      // The wardrobe list left the item out while it was processing, and shows the old
      // photo elsewhere: bring both up to date now rather than at the next slow poll.
      invalidatePrimaryImageQueries(queryClient, item.id);
      if (item.status === 'ready') {
        reportPhoto.current({
          id: item.id,
          type: item.type,
          name: item.name ?? null,
          thumbnail_url: item.thumbnail_url,
          image_url: item.image_url,
          medium_url: item.medium_url,
        });
      } else if (item.status === 'error') {
        reportFailure.current?.(item.id);
        toast.error(t('removeBackgroundFailed', { name: removal.label }));
      } else {
        toast.error(t('removeBackgroundError', { name: removal.label }));
      }
    });
  }, [results, ids, removals, finish, queryClient, t]);

  const start = useCallback(
    (item: StudioItem) => {
      setRemovals((all) => ({
        ...all,
        [item.id]: {
          photo: photoPath(item.image_url),
          started: false,
          label: item.name || typeLabel(item.type),
        },
      }));
      // Not mutate's onError, which only runs for the latest of several requests. The app-wide
      // error toast already says why the request failed.
      removeBackground.mutateAsync({ id: item.id }).catch(() => finish(item.id));
    },
    [removeBackground, finish, typeLabel]
  );

  return {
    /** Null when this server does not remove backgrounds. */
    start: features?.background_removal ? start : null,
    removing: ids,
  };
}
