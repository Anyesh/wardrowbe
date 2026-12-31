// Listed first in the picker; the rest follow by name.
export const COMMON_CURRENCIES = [
  'EUR', 'USD', 'GBP', 'JPY', 'CNY', 'KRW', 'TWD', 'TRY', 'CAD', 'AUD', 'CHF',
];

// What the API accepts for a price: a non-negative amount with at most two decimals.
const PRICE_PATTERN = /^\d{1,8}(\.\d{1,2})?$/;

// A typed price as the API takes it, null when empty, undefined when it is not a price. Prices are
// typed into text inputs because a number input can drop a decimal comma, turning "12,50" into 1250.
export function parsePrice(text: string): string | null | undefined {
  const price = text.trim().replace(',', '.');
  if (!price) return null;
  return PRICE_PATTERN.test(price) ? price : undefined;
}

// An amount in the user's locale. Without a currency it is a plain number with its cents.
// With one, Intl adds the symbol and rounds to the decimals that currency has. The narrow symbol
// is the same in every language, while the default one is "$", "USD" or "$US" depending on it.
export function formatPrice(
  value: string | number,
  locale: string,
  currency?: string | null
): string {
  return Number(value).toLocaleString(
    locale,
    currency
      ? { style: 'currency', currency, currencyDisplay: 'narrowSymbol' }
      : { minimumFractionDigits: 2, maximumFractionDigits: 2 }
  );
}

export interface CurrencyOption {
  code: string;
  label: string;
}

// `selected` is always listed, even when this browser does not know it.
export function currencyOptions(
  locale: string,
  selected?: string | null
): { common: CurrencyOption[]; others: CurrencyOption[] } {
  const names = new Intl.DisplayNames(locale, { type: 'currency' });
  // Many symbols are shared ("$", "¥", "kr"), so the label carries the code instead.
  const option = (code: string): CurrencyOption => {
    const name = names.of(code) ?? code;
    return {
      code,
      label: name === code ? code : `${name.charAt(0).toLocaleUpperCase(locale)}${name.slice(1)} (${code})`,
    };
  };

  // Browsers from before 2022 cannot list the currencies: they get the common ones.
  const known = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('currency') : [];
  const others = new Set([...known, ...(selected ? [selected] : [])]);
  COMMON_CURRENCIES.forEach((code) => others.delete(code));

  return {
    common: COMMON_CURRENCIES.map(option),
    others: Array.from(others, option).sort((a, b) => a.label.localeCompare(b.label, locale)),
  };
}
