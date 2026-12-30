import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { SpendingByBrandChart, SpendingByTypeChart, SpendingByYearChart } from '@/components/spending-charts'
import type { SpendingStats } from '@/lib/hooks/use-analytics'

vi.mock('next-intl', () => ({
  useLocale: () => 'it',
  useTranslations: () => (key: string, values?: Record<string, unknown>) =>
    values ? `${key} ${JSON.stringify(values)}` : key,
}))
const preferences = vi.hoisted(() => ({ currency: null as string | null }))
vi.mock('@/lib/hooks/use-preferences', () => ({ usePreferences: () => ({ data: preferences }) }))
vi.mock('@/lib/hooks/use-translated-constants', () => ({
  useTypeLabel: () => (type: string) => `type:${type}`,
}))

const spending: SpendingStats = {
  total: 1230.5,
  priced_items: 4,
  average: 307.63,
  by_year: [
    { year: 2023, total: 80, count: 1 },
    { year: 2024, total: 1050.5, count: 2 },
  ],
  undated_total: 100,
  undated_count: 1,
  by_type: [
    { type: 'coat', total: 1000, count: 1 },
    { type: 'jeans', total: 230.5, count: 3 },
  ],
  by_brand: [
    { brand: 'Uniqlo', total: 1000, count: 1 },
    { brand: 'adidas', total: 130.5, count: 2 },
  ],
  unbranded_total: 100,
  unbranded_count: 1,
}

describe('spending charts', () => {
  beforeEach(() => {
    preferences.currency = null
  })

  // Italian groups thousands only from five digits on, so 1050,50 has no separator.
  it('lists each year with its amount in the app locale, and the undated rest', () => {
    render(<SpendingByYearChart spending={spending} />)

    const rows = screen.getAllByRole('listitem')
    expect(rows.map((row) => row.textContent)).toEqual(['202380,00', '20241050,50'])
    expect(screen.getByText(/byYear\.undated .*"amount":"100,00".*"count":1/)).toBeInTheDocument()
  })

  it('scales the bars to the biggest amount', () => {
    render(<SpendingByYearChart spending={spending} />)
    // The bar's fill is shifted left by what is missing from 100%.
    const missing = screen
      .getAllByRole('progressbar')
      .map((bar) => parseFloat((bar.firstElementChild as HTMLElement).style.transform.replace('translateX(-', '')))
    expect(missing[1]).toBe(0)
    expect(missing[0]).toBeCloseTo(100 - (80 / 1050.5) * 100)
  })

  it('lists clothing types in the order the API sends, biggest spend first', () => {
    render(<SpendingByTypeChart spending={spending} />)
    const rows = screen.getAllByRole('listitem')
    expect(rows.map((row) => row.textContent)).toEqual(['type:coat1000,00', 'type:jeans230,50'])
  })

  it('lists brands as they were written, and the unbranded rest', () => {
    render(<SpendingByBrandChart spending={spending} />)
    const rows = screen.getAllByRole('listitem')
    expect(rows.map((row) => row.textContent)).toEqual(['Uniqlo1000,00', 'adidas130,50'])
    expect(screen.getByText('adidas')).not.toHaveClass('capitalize')
    expect(screen.getByText(/byBrand\.unbranded .*"amount":"100,00".*"count":1/)).toBeInTheDocument()
    expect(screen.queryByText(/byBrand\.others/)).not.toBeInTheDocument()
  })

  it('lists the ten biggest brands and adds up the others', () => {
    const by_brand = Array.from({ length: 12 }, (_, i) => ({ brand: `b${i}`, total: 120 - i * 10, count: 1 }))
    render(<SpendingByBrandChart spending={{ ...spending, by_brand }} />)
    expect(screen.getAllByRole('listitem')).toHaveLength(10)
    expect(screen.getByText(/byBrand\.others .*"amount":"30,00".*"count":2/)).toBeInTheDocument()
  })

  it('shows the years when every priced item is undated', () => {
    render(<SpendingByYearChart spending={{ ...spending, by_year: [] }} />)
    expect(screen.queryByText('noData')).not.toBeInTheDocument()
    expect(screen.getByText(/byYear\.undated/)).toBeInTheDocument()
  })

  it('says there is no data when nothing has a price', () => {
    const empty = { ...spending, by_year: [], by_type: [], by_brand: [], undated_count: 0, unbranded_count: 0 }
    render(
      <>
        <SpendingByYearChart spending={empty} />
        <SpendingByTypeChart spending={empty} />
        <SpendingByBrandChart spending={empty} />
      </>,
    )
    expect(screen.getAllByText('noData')).toHaveLength(3)
  })

  it('shows the amounts in the currency picked in Settings', () => {
    preferences.currency = 'EUR'
    render(<SpendingByYearChart spending={spending} />)

    const rows = screen.getAllByRole('listitem')
    expect(rows.map((row) => row.textContent?.replace(/\s/g, ' '))).toEqual(['202380,00 €', '20241050,50 €'])
    expect(screen.getByText(/"amount":"100,00\s€"/)).toBeInTheDocument()
  })
})
