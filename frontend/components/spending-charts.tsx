'use client';

import { useLocale, useTranslations } from 'next-intl';
import { Progress } from '@/components/ui/progress';
import type { SpendingStats } from '@/lib/hooks/use-analytics';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';
import { formatPrice } from '@/lib/utils';

// Rows in the style of the "Item types" card: a label, a bar scaled to the biggest amount, and
// the amount. One series, so no legend: the card title names it.

interface Row {
  key: string;
  label: string;
  total: number;
  count: number;
}

function SpendingRows({ rows, label }: { rows: Row[]; label: string }) {
  const t = useTranslations('analytics.spending');
  const locale = useLocale();
  const max = Math.max(...rows.map((row) => row.total), 0);

  return (
    <div role="list" aria-label={label} className="space-y-3">
      {rows.map((row) => (
        <div
          key={row.key}
          role="listitem"
          title={t('itemCount', { count: row.count })}
          className="flex items-center justify-between gap-3"
        >
          <span className="truncate capitalize">{row.label}</span>
          <div className="flex flex-shrink-0 items-center gap-2">
            <Progress value={max > 0 ? (row.total / max) * 100 : 0} className="h-2 w-24" />
            <span className="w-20 text-right text-sm text-muted-foreground">
              {formatPrice(row.total, locale)}
            </span>
          </div>
        </div>
      ))}
    </div>
  );
}

export function SpendingByYearChart({ spending }: { spending: SpendingStats }) {
  const t = useTranslations('analytics.spending');
  const locale = useLocale();

  if (spending.by_year.length === 0 && spending.undated_count === 0) {
    return <p className="text-sm text-muted-foreground">{t('noData')}</p>;
  }

  return (
    <div className="space-y-3">
      <SpendingRows
        label={t('byYear.title')}
        rows={spending.by_year.map((year) => ({
          key: String(year.year),
          label: String(year.year),
          total: year.total,
          count: year.count,
        }))}
      />
      {spending.undated_count > 0 && (
        <p className="text-xs text-muted-foreground">
          {t('byYear.undated', {
            amount: formatPrice(spending.undated_total, locale),
            count: spending.undated_count,
          })}
        </p>
      )}
    </div>
  );
}

export function SpendingByTypeChart({ spending }: { spending: SpendingStats }) {
  const t = useTranslations('analytics.spending');
  const typeLabel = useTypeLabel();

  if (spending.by_type.length === 0) {
    return <p className="text-sm text-muted-foreground">{t('noData')}</p>;
  }

  return (
    <SpendingRows
      label={t('byType.title')}
      rows={spending.by_type.map((row) => ({
        key: row.type,
        label: typeLabel(row.type),
        total: row.total,
        count: row.count,
      }))}
    />
  );
}
