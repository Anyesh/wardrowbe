'use client';

import { Network } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { GraphItemThumb } from '@/components/graph/graph-item-thumb';
import { useGraphOutfits, type GraphOutfit } from '@/lib/hooks/use-graph';
import { catalogLabel, useTypeLabel, type CatalogTranslator } from '@/lib/hooks/use-translated-constants';

// Reasons that count against a look; every other code is a point in its favour.
const WARNING_REASONS = new Set(['COLOR_CLASH', 'FORMALITY_FAR', 'PATTERN_CLASH']);

export function scorePercent(score: number): number {
  return Math.round(Math.min(1, Math.max(0, score)) * 100);
}

function LookCard({ outfit }: { outfit: GraphOutfit }) {
  const t = useTranslations('graph');
  const typeLabel = useTypeLabel();
  const reasonLabel = catalogLabel(useTranslations('graph.reasons') as unknown as CatalogTranslator);
  const silhouetteLabel = catalogLabel(
    useTranslations('graph.silhouettes') as unknown as CatalogTranslator
  );

  return (
    <Card>
      <CardContent className="space-y-3 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm text-muted-foreground">{silhouetteLabel(outfit.silhouette)}</span>
          <Badge>{t('looks.score', { score: scorePercent(outfit.score) })}</Badge>
        </div>
        <div className="flex gap-2 overflow-x-auto">
          {outfit.items.map((item) => (
            <GraphItemThumb key={item.id} item={item} label={item.name || typeLabel(item.type)} />
          ))}
        </div>
        <div className="flex flex-wrap gap-1">
          {outfit.reasons.map((reason) => (
            <Badge
              key={reason.code}
              variant={WARNING_REASONS.has(reason.code) ? 'destructive' : 'secondary'}
            >
              {reasonLabel(reason.code)}
            </Badge>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

export function GraphLooks() {
  const t = useTranslations('graph');
  const { data, isLoading, isError } = useGraphOutfits();

  if (isLoading) {
    return (
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {[1, 2, 3].map((i) => (
          <Skeleton key={i} className="h-48 w-full" />
        ))}
      </div>
    );
  }
  if (isError) {
    return <p className="py-8 text-center text-muted-foreground">{t('looks.loadError')}</p>;
  }
  if (!data || data.outfits.length === 0) {
    return (
      <div className="flex flex-col items-center px-4 py-16 text-center">
        <div className="mb-4 rounded-full bg-muted p-6">
          <Network className="h-12 w-12 text-muted-foreground" aria-hidden="true" />
        </div>
        <h3 className="mb-2 text-lg font-semibold">{t('looks.empty.title')}</h3>
        <p className="max-w-sm text-muted-foreground">{t('looks.empty.description')}</p>
      </div>
    );
  }
  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
      {data.outfits.map((outfit) => (
        <LookCard key={outfit.items.map((i) => i.id).join('-')} outfit={outfit} />
      ))}
    </div>
  );
}
