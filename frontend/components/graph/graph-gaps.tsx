'use client';

import { useTranslations } from 'next-intl';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { GraphItemThumb } from '@/components/graph/graph-item-thumb';
import { GRAPH_COUNT_CAP, useGraphGaps } from '@/lib/hooks/use-graph';
import { catalogLabel, useTypeLabel, type CatalogTranslator } from '@/lib/hooks/use-translated-constants';

export function GraphGaps() {
  const t = useTranslations('graph');
  const typeLabel = useTypeLabel();
  const archetypeLabel = catalogLabel(
    useTranslations('graph.archetypes') as unknown as CatalogTranslator
  );
  const { data, isLoading, isError } = useGraphGaps();

  if (isLoading) return <Skeleton className="h-64 w-full" />;
  if (isError || !data) {
    return <p className="py-8 text-center text-muted-foreground">{t('gaps.loadError')}</p>;
  }

  const total = data.total_outfits;
  return (
    <div className="space-y-6">
      <p className="text-sm text-muted-foreground">
        {total >= GRAPH_COUNT_CAP
          ? t('gaps.totalAtLeast', { count: total })
          : t('gaps.total', { count: total })}
      </p>

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">{t('gaps.orphans.title')}</CardTitle>
          <CardDescription>{t('gaps.orphans.description')}</CardDescription>
        </CardHeader>
        <CardContent>
          {data.orphans.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t('gaps.orphans.none')}</p>
          ) : (
            <ul className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6">
              {data.orphans.map(({ item, outfits }) => (
                <li key={item.id} className="space-y-1">
                  <GraphItemThumb item={item} label={item.name || typeLabel(item.type)} />
                  <Badge variant="outline">{t('gaps.orphans.looks', { count: outfits })}</Badge>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">{t('gaps.suggestions.title')}</CardTitle>
          <CardDescription>{t('gaps.suggestions.description')}</CardDescription>
        </CardHeader>
        <CardContent>
          {data.suggestions.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t('gaps.suggestions.none')}</p>
          ) : (
            <ul className="space-y-3">
              {data.suggestions.map((suggestion) => (
                <li key={suggestion.name} className="flex items-center gap-3">
                  <span className="flex gap-1" aria-hidden="true">
                    {suggestion.colors.map((hex) => (
                      <span
                        key={hex}
                        className="h-5 w-5 rounded-full border"
                        style={{ backgroundColor: hex }}
                      />
                    ))}
                  </span>
                  <span className="flex-1 font-medium">{archetypeLabel(suggestion.name)}</span>
                  <Badge variant="secondary">
                    {t('gaps.suggestions.newLooks', { count: suggestion.new_outfits })}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
