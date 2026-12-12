import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ItemDetailDialog } from '@/components/item-detail-dialog'
import type { Item } from '@/lib/types'
import { emptyApiGet } from './api-mocks'
import { api } from '@/lib/api'
import { toast } from 'sonner'
import {
  FIT_VALUES,
  ITEM_STYLE_VALUES,
  PATTERN_VALUES,
  SEASON_VALUES,
} from '@/lib/generated/garment-vocabulary'

vi.unmock('next-intl')
vi.mock('@/lib/api', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

beforeEach(() => {
  vi.mocked(api.get).mockImplementation(emptyApiGet)
})

function messages(locale: string, namespace: string) {
  return JSON.parse(
    readFileSync(resolve(__dirname, '..', 'messages', locale, `${namespace}.json`), 'utf8'),
  )
}

function wrapperFor(locale: string) {
  const all = Object.fromEntries(
    ['wardrobe', 'constants', 'common'].map((ns) => [ns, messages(locale, ns)]),
  )
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <NextIntlClientProvider locale={locale} messages={all} onError={() => {}}>
          {children}
        </NextIntlClientProvider>
      </QueryClientProvider>
    )
  }
}

const item = {
  id: 'i1',
  type: 'shirt',
  status: 'ready',
  tags: {
    colors: ['navy'],
    pattern: 'striped',
    style: ['preppy'],
    season: ['all-season'],
    fit: 'slim',
  },
  images: [],
  image_url: 'https://example.test/i1.jpg',
  thumbnail_url: 'https://example.test/i1-thumb.jpg',
  wear_count: 0,
  wears_since_wash: 0,
  effective_wash_interval: 3,
} as unknown as Item

describe('item tag labels', () => {
  it.each([
    ['patterns', PATTERN_VALUES],
    ['fits', FIT_VALUES],
    ['styles', ITEM_STYLE_VALUES],
    ['seasons', SEASON_VALUES],
  ])('has a constants label for every value in the %s vocabulary', (namespace, values) => {
    expect(values.length).toBeGreaterThan(3)
    const labels = messages('en', 'constants')[namespace] ?? {}
    for (const value of values) expect(Object.keys(labels), value).toContain(value)
  })

  it('shows the AI tags in the user language', () => {
    render(<ItemDetailDialog item={item} open onOpenChange={() => {}} />, {
      wrapper: wrapperFor('de'),
    })

    const constants = messages('de', 'constants')
    for (const label of [
      constants.colors.navy,
      constants.patterns.striped,
      constants.styles.preppy,
      constants.seasons['all-season'],
    ])
      expect(screen.getByText(label)).toBeInTheDocument()
    for (const raw of ['navy', 'striped', 'preppy', 'all-season'])
      expect(screen.queryByText(raw)).not.toBeInTheDocument()
  })
})

describe('log wear', () => {
  it('logs one wear, toasts and refetches the wear history', async () => {
    vi.mocked(api.get).mockClear()
    let finish: (value: unknown) => void = () => {}
    vi.mocked(api.post).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    render(<ItemDetailDialog item={item} open onOpenChange={() => {}} />, {
      wrapper: wrapperFor('en'),
    })
    const historyFetches = () =>
      vi.mocked(api.get).mock.calls.filter(([path]) => path.startsWith('/items/i1/history')).length
    await waitFor(() => expect(historyFetches()).toBe(1))

    const button = screen.getByRole('button', { name: 'Log wear' })
    fireEvent.click(button)
    await waitFor(() => expect(button).toBeDisabled())
    fireEvent.click(button)
    await act(async () => finish(item))

    expect(api.post).toHaveBeenCalledTimes(1)
    expect(api.post).toHaveBeenCalledWith('/items/i1/wear', { worn_at: undefined, occasion: undefined })
    expect(toast.success).toHaveBeenCalledWith(messages('en', 'wardrobe').itemDetail.actions.wearLogged)
    await waitFor(() => expect(historyFetches()).toBe(2))
  })
})

describe('edit toggle', () => {
  it('keeps the close button as the only X and shows a pressed pencil while editing', () => {
    const onOpenChange = vi.fn()
    const nameField = messages('en', 'wardrobe').itemDetail.placeholders.itemName
    render(<ItemDetailDialog item={item} open onOpenChange={onOpenChange} />, {
      wrapper: wrapperFor('en'),
    })

    fireEvent.click(screen.getByRole('button', { name: 'Edit item' }))
    expect(screen.getByPlaceholderText(nameField)).toBeInTheDocument()

    // The shadcn close button is still in the DOM, hidden only by a Tailwind class jsdom ignores.
    const header = screen.getByTitle('Close').parentElement as HTMLElement
    expect(within(header).getAllByRole('button', { name: 'Close' })).toHaveLength(1)
    expect(header.querySelectorAll('svg.lucide-x')).toHaveLength(1)

    const toggle = screen.getByRole('button', { name: 'Edit item', pressed: true })
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(toggle.querySelector('svg.lucide-pencil')).not.toBeNull()

    fireEvent.click(toggle)
    expect(screen.queryByPlaceholderText(nameField)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Edit item' })).toHaveAttribute('aria-pressed', 'false')
    expect(onOpenChange).not.toHaveBeenCalled()
  })
})
