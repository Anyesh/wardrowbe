'use client';

import { useEffect, useRef } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { API_BASE_PATH, apiErrorFromBody, getAccessToken, networkErrorNow } from '@/lib/api';
import { applySuggestion, type PhotoGroups } from '@/lib/photo-groups';
import { shrinkPhoto } from '@/lib/shrink-photo';
import { chunkArray } from '@/lib/utils';

// The server's MAX_GROUPING_PHOTOS.
export const GROUPING_BATCH_SIZE = 20;

export interface GroupablePhoto {
  id: string;
  file: File;
}

async function suggestBatch(photos: GroupablePhoto[], token: string | null): Promise<string[][]> {
  const formData = new FormData();
  // One at a time: decoding a whole batch of phone photos at once can exhaust a phone's memory.
  for (const { file } of photos) {
    const small = await shrinkPhoto(file);
    formData.append('images', small, small.name);
  }
  const response = await fetch(`${API_BASE_PATH}/items/suggest-groups`, {
    method: 'POST',
    body: formData,
    credentials: 'include',
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  }).catch(() => {
    throw networkErrorNow();
  });
  if (!response.ok) {
    throw apiErrorFromBody(response.status, await response.json().catch(() => ({})));
  }
  const body = (await response.json().catch(() => null)) as { groups?: number[][] } | null;
  if (!Array.isArray(body?.groups)) throw apiErrorFromBody(response.status, body);
  return body.groups.map((group) => group.flatMap((index) => photos[index]?.id ?? []));
}

export interface SuggestionResult {
  // How many items the photos make now, and whether the AI changed anything.
  items: number;
  changed: boolean;
}

// Asks the AI which photos show the same garment and sorts them into groups accordingly. Past
// the batch size, photos of one garment that fall into different batches stay apart, for the
// user to join. Each batch is applied as it arrives, so a later failure costs only the rest.
export function useSuggestPhotoGroups(
  groups: PhotoGroups,
  onGroupsChange: (update: (groups: PhotoGroups) => PhotoGroups) => void
) {
  const { data: session } = useSession();
  const latest = useRef(groups);
  useEffect(() => {
    latest.current = groups;
    // Nothing is left to ask about once the dialog is gone.
    return () => {
      latest.current = [];
    };
  }, [groups]);

  return useMutation({
    mutationFn: async (photos: GroupablePhoto[]): Promise<SuggestionResult> => {
      const token = session?.accessToken || getAccessToken();
      let changed = false;
      for (const batch of chunkArray(photos, GROUPING_BATCH_SIZE)) {
        const present = new Set(latest.current.flat());
        const waiting = batch.filter((photo) => present.has(photo.id));
        if (waiting.length < 2) continue;

        const suggestion = await suggestBatch(waiting, token);
        const next = applySuggestion(latest.current, suggestion);
        changed = changed || next !== latest.current;
        latest.current = next;
        onGroupsChange((current) => applySuggestion(current, suggestion));
      }
      return { items: latest.current.length, changed };
    },
  });
}
