'use client';

import { useTranslations } from 'next-intl';
import { Progress } from '@/components/ui/progress';
import type { SpendingStats } from '@/lib/hooks/use-analytics';
import { useFormatPrice } from '@/lib/hooks/use-format-price';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';
import { cn } from '@/lib/utils';

// Rows in the style of the "Item types" card: a label, a bar scaled to the biggest amount, and
// the amount. One series, so no legend: the card title names it.

interface Row {
  key: string;
  label: string;
  total: number;
  count: number;
}

function SpendingRows({
  rows,
  label,
  labelClassName,
}: {
  rows: Row[];
  label: string;
  labelClassName?: string;
}) {
  const t = useTranslations('analytics.spending');
  const formatPrice = useFormatPrice();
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
          <span className={cn('truncate', labelClassName)}>{row.label}</span>
          <div className="flex flex-shrink-0 items-center gap-2">
            <Progress value={max > 0 ? (row.total / max) * 100 : 0} className="h-2 w-12 sm:w-24" />
            <span className="min-w-24 whitespace-nowrap text-right text-sm text-muted-foreground">
              {formatPrice(row.total)}
            </span>
          </div>
        </div>
      ))}
    </div>
  );
}

export function SpendingByYearChart({ spending }: { spending: SpendingStats }) {
  const t = useTranslations('analytics.spending');
  const formatPrice = useFormatPrice();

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
            amount: formatPrice(spending.undated_total),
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
      labelClassName="capitalize"
      rows={spending.by_type.map((row) => ({
        key: row.type,
        label: typeLabel(row.type),
        total: row.total,
        count: row.count,
      }))}
    />
  );
}

// A wardrobe can have dozens of brands: the biggest are listed, the rest are added up.
const MAX_BRANDS = 10;

export function SpendingByBrandChart({ spending }: { spending: SpendingStats }) {
  const t = useTranslations('analytics.spending');
  const formatPrice = useFormatPrice();

  if (spending.by_brand.length === 0 && spending.unbranded_count === 0) {
    return <p className="text-sm text-muted-foreground">{t('noData')}</p>;
  }

  const rest = spending.by_brand.slice(MAX_BRANDS);

  return (
    <div className="space-y-3">
      <SpendingRows
        label={t('byBrand.title')}
        rows={spending.by_brand.slice(0, MAX_BRANDS).map((row) => ({
          key: row.brand,
          label: row.brand,
          total: row.total,
          count: row.count,
        }))}
      />
      {rest.length > 0 && (
        <p className="text-xs text-muted-foreground">
          {t('byBrand.others', {
            amount: formatPrice(rest.reduce((sum, row) => sum + row.total, 0)),
            count: rest.length,
          })}
        </p>
      )}
      {spending.unbranded_count > 0 && (
        <p className="text-xs text-muted-foreground">
          {t('byBrand.unbranded', {
            amount: formatPrice(spending.unbranded_total),
            count: spending.unbranded_count,
          })}
        </p>
      )}
    </div>
  );
}
