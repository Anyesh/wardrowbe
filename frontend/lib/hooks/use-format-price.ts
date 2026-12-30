'use client';

import { useCallback } from 'react';
import { useLocale } from 'next-intl';
import { formatPrice } from '@/lib/currency';
import { usePreferences } from '@/lib/hooks/use-preferences';

/** Formats an amount in the app's language and the currency picked in Settings, if any. */
export function useFormatPrice() {
  const locale = useLocale();
  const currency = usePreferences().data?.currency;

  return useCallback(
    (value: string | number) => formatPrice(value, locale, currency),
    [locale, currency]
  );
}
