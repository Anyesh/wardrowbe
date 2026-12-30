import { useQuery } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { api } from '@/lib/api';
import { useSetTokenIfAvailable } from '@/lib/hooks/use-session-token';
import { queryKeys } from '@/lib/hooks/query-keys';
import { SLOW_STALE_TIME } from '@/lib/hooks/query-timing';
import type { KeyedInsight } from '@/lib/insights';

export interface ColorDistribution {
  color: string;
  count: number;
  percentage: number;
}

export interface TypeDistribution {
  type: string;
  count: number;
  percentage: number;
}

export interface WearStats {
  id: string;
  name: string | null;
  type: string;
  primary_color: string | null;
  thumbnail_path: string | null;
  thumbnail_url: string | null;
  wear_count: number;
  last_worn_at: string | null;
}

export interface AcceptanceRateTrend {
  period: string;
  period_start: string;
  total: number;
  accepted: number;
  rejected: number;
  rate: number;
}

export interface WardrobeStats {
  total_items: number;
  items_by_status: Record<string, number>;
  total_outfits: number;
  outfits_this_week: number;
  outfits_this_month: number;
  acceptance_rate: number | null;
  average_rating: number | null;
  total_wears: number;
}

export interface SpendingByYear {
  year: number;
  total: number;
  count: number;
}

export interface SpendingByType {
  type: string;
  total: number;
  count: number;
}

export interface SpendingByBrand {
  brand: string;
  total: number;
  count: number;
}

// Over the items still in the wardrobe that have a purchase price. Plain amounts: the
// currency picked in Settings is only a label, added when they are shown.
export interface SpendingStats {
  total: number;
  priced_items: number;
  average: number | null;
  by_year: SpendingByYear[];
  undated_total: number;
  undated_count: number;
  by_type: SpendingByType[];
  by_brand: SpendingByBrand[];
  unbranded_total: number;
  unbranded_count: number;
}

export interface AnalyticsData {
  wardrobe: WardrobeStats;
  color_distribution: ColorDistribution[];
  type_distribution: TypeDistribution[];
  most_worn: WearStats[];
  least_worn: WearStats[];
  never_worn: WearStats[];
  acceptance_trend: AcceptanceRateTrend[];
  // Missing from API versions that predate purchase prices.
  spending?: SpendingStats;
  // English sentences from older API versions; insight_items is what the UI renders.
  insights: string[];
  insight_items?: KeyedInsight[];
}

export function useAnalytics(days = 30) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.analytics.summary(days),
    queryFn: () => api.get<AnalyticsData>('/analytics', {
      params: { days: String(days) },
    }),
    enabled: status !== 'loading',
    staleTime: SLOW_STALE_TIME,
  });
}
