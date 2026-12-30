'use client';

import { useMemo } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { currencyOptions } from '@/lib/currency';

// A Select item cannot have an empty value.
const NONE = 'none';

interface CurrencySelectProps {
  id?: string;
  value: string | null;
  onChange: (currency: string | null) => void;
}

export function CurrencySelect({ id, value, onChange }: CurrencySelectProps) {
  const t = useTranslations('settings.prices');
  const locale = useLocale();
  const { common, others } = useMemo(() => currencyOptions(locale, value), [locale, value]);

  return (
    <Select value={value ?? NONE} onValueChange={(v) => onChange(v === NONE ? null : v)}>
      <SelectTrigger id={id}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>{t('none')}</SelectItem>
        <SelectGroup>
          <SelectLabel>{t('common')}</SelectLabel>
          {common.map(({ code, label }) => (
            <SelectItem key={code} value={code}>
              {label}
            </SelectItem>
          ))}
        </SelectGroup>
        {others.length > 0 && (
          <SelectGroup>
            <SelectLabel>{t('others')}</SelectLabel>
            {others.map(({ code, label }) => (
              <SelectItem key={code} value={code}>
                {label}
              </SelectItem>
            ))}
          </SelectGroup>
        )}
      </SelectContent>
    </Select>
  );
}
