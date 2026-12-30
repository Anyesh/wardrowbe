import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { CurrencySelect } from '@/components/currency-select'
import { COMMON_CURRENCIES, currencyOptions, formatPrice, parsePrice } from '@/lib/currency'

// Intl puts no-break spaces between amount and symbol.
const plain = (text: string) => text.replace(/\s/g, ' ')

describe('formatPrice', () => {
  it('is a plain number with its cents when no currency is picked', () => {
    expect(formatPrice('49.9', 'en')).toBe('49.90')
    expect(formatPrice('49.9', 'it', null)).toBe('49,90')
  })

  it('places the symbol as the language does', () => {
    expect(plain(formatPrice('49.9', 'en', 'EUR'))).toBe('€49.90')
    expect(plain(formatPrice('49.9', 'it', 'EUR'))).toBe('49,90 €')
  })

  it('uses the same short symbol in every language', () => {
    expect(['en', 'it', 'fr', 'es', 'ko'].map((l) => plain(formatPrice(5, l, 'USD')))).toEqual([
      '$5.00',
      '5,00 $',
      '5,00 $',
      '5,00 $',
      '$5.00',
    ])
  })

  it('uses the decimals of the currency', () => {
    expect(plain(formatPrice('1200', 'en', 'JPY'))).toBe('¥1,200')
  })

  it('shows the code of a currency without a symbol', () => {
    expect(plain(formatPrice(5, 'en', 'CHF'))).toBe('CHF 5.00')
  })
})

describe('parsePrice', () => {
  it.each([
    ['12.50', '12.50'],
    ['12,50', '12.50'],
    [' 40 ', '40'],
    ['', null],
    ['  ', null],
  ])('reads %j as %j', (text, price) => {
    expect(parsePrice(text)).toBe(price)
  })

  it.each(['1.234', '1,234', '1.234,50', '-1', '12.5e', 'abc', '999999999'])('refuses %j', (text) => {
    expect(parsePrice(text)).toBeUndefined()
  })
})

describe('currencyOptions', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('names currencies in the language, with their code, each one once', () => {
    const { common, others } = currencyOptions('it')
    expect(common[0]).toEqual({ code: 'EUR', label: 'Euro (EUR)' })
    expect(common.map((o) => o.code)).toEqual(COMMON_CURRENCIES)

    const codes = [...common, ...others].map((o) => o.code)
    expect(codes).toContain('SEK')
    expect(new Set(codes).size).toBe(codes.length)
  })

  it('keeps the picked currency when the browser cannot list any', () => {
    vi.stubGlobal('Intl', { ...Intl, DisplayNames: Intl.DisplayNames, supportedValuesOf: undefined })
    expect(currencyOptions('en', 'SEK').others.map((o) => o.code)).toEqual(['SEK'])
    expect(currencyOptions('en', 'EUR').others).toEqual([])
  })
})

describe('CurrencySelect', () => {
  beforeAll(() => {
    // Radix Select calls these on open; jsdom does not implement them.
    Element.prototype.scrollIntoView = vi.fn()
    Element.prototype.hasPointerCapture = vi.fn(() => false)
    Element.prototype.releasePointerCapture = vi.fn()
  })

  const pick = (name: string | RegExp) => {
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Enter' })
    fireEvent.keyDown(screen.getByRole('option', { name }), { key: 'Enter' })
  }

  it('passes on the code that was picked', () => {
    const onChange = vi.fn()
    render(<CurrencySelect value={null} onChange={onChange} />)
    pick(/\(EUR\)/)
    expect(onChange).toHaveBeenCalledWith('EUR')
  })

  it('goes back to no currency with null', () => {
    const onChange = vi.fn()
    render(<CurrencySelect value="EUR" onChange={onChange} />)
    pick('none')
    expect(onChange).toHaveBeenCalledWith(null)
  })
})
