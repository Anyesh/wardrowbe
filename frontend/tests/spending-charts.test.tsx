import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { SpendingByTypeChart, SpendingByYearChart } from '@/components/spending-charts'
import type { SpendingStats } from '@/lib/hooks/use-analytics'

vi.mock('next-intl', () => ({
  useLocale: () => 'it',
  useTranslations: () => (key: string, values?: Record<string, unknown>) =>
    values ? `${key} ${JSON.stringify(values)}` : key,
}))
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
}

describe('spending charts', () => {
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

  it('shows the years when every priced item is undated', () => {
    render(<SpendingByYearChart spending={{ ...spending, by_year: [] }} />)
    expect(screen.queryByText('noData')).not.toBeInTheDocument()
    expect(screen.getByText(/byYear\.undated/)).toBeInTheDocument()
  })

  it('says there is no data when nothing has a price', () => {
    const empty = { ...spending, by_year: [], by_type: [], undated_count: 0 }
    render(
      <>
        <SpendingByYearChart spending={empty} />
        <SpendingByTypeChart spending={empty} />
      </>,
    )
    expect(screen.getAllByText('noData')).toHaveLength(2)
  })
})
