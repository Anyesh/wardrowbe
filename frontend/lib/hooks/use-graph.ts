'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { api } from '@/lib/api';
import { useSetTokenIfAvailable, applySessionToken } from '@/lib/hooks/use-session-token';
import { queryKeys } from '@/lib/hooks/query-keys';
import { DEFAULT_STALE_TIME, SLOW_STALE_TIME } from '@/lib/hooks/query-timing';

export interface GraphReason {
  code: string;
  score: number;
}

export interface GraphItem {
  id: string;
  type: string;
  subtype: string | null;
  name: string | null;
  primary_color: string | null;
  thumbnail_url: string | null;
}

export interface GraphOutfit {
  silhouette: string;
  score: number;
  reasons: GraphReason[];
  weakest_pair: string[];
  weakest_weight: number;
  items: GraphItem[];
}

export interface GraphOutfitList {
  outfits: GraphOutfit[];
  pieces_in_graph: number;
}

export interface GraphOrphan {
  item: GraphItem;
  outfits: number;
  centrality: number;
}

export interface GraphSuggestion {
  name: string;
  type: string;
  colors: string[];
  formality: string | null;
  seasons: string[];
  new_outfits: number;
}

export interface GraphGaps {
  total_outfits: number;
  orphans: GraphOrphan[];
  suggestions: GraphSuggestion[];
}

export interface GraphStatus {
  enabled: boolean;
  eligible_items: number;
  profiled_items: number;
  edges: number;
  engine_version: string;
}

export interface GraphResync {
  queued: number;
  failed: number;
}

// The server stops counting looks at this number, so a total that reaches it means "at least".
export const GRAPH_COUNT_CAP = 5000;

export function useGraphStatus() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.graph.status,
    queryFn: () => api.get<GraphStatus>('/graph/status'),
    enabled: status !== 'loading',
    staleTime: DEFAULT_STALE_TIME,
  });
}

export function useGraphOutfits(topN = 6, enabled = true) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.graph.outfits(topN),
    queryFn: () => api.get<GraphOutfitList>('/graph/outfits', { params: { top_n: String(topN) } }),
    enabled: enabled && status !== 'loading',
    staleTime: DEFAULT_STALE_TIME,
  });
}

// The report is the heavy call (rate limited server side), so it only runs once its tab opens.
export function useGraphGaps(enabled = true) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.graph.gaps,
    queryFn: () => api.get<GraphGaps>('/graph/gaps'),
    enabled: enabled && status !== 'loading',
    staleTime: SLOW_STALE_TIME,
  });
}

export function useResyncGraph() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async () => {
      applySessionToken(session);
      return api.post<GraphResync>('/graph/resync');
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.graph.all });
    },
  });
}
