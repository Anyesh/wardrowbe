import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { toast } from 'sonner'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { ItemDetailDialog } from '@/components/item-detail-dialog'
import { ApiError, api } from '@/lib/api'
import { createQueryClient } from '@/lib/query-client'
import type { Item } from '@/lib/types'

vi.unmock('next-intl')
vi.mock('@/lib/api', async () => ({
  ...(await vi.importActual('@/lib/api')),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))
// The outfits-and-pairings list has its own tests and its own queries.
vi.mock('@/components/item-usage', () => ({ ItemUsage: () => null }))

function catalog(namespace: string) {
  return JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
}
const wardrobe = catalog('wardrobe')
const labels = wardrobe.itemDetail
const errorLabels = catalog('errors')

function Wrapper({ children }: { children: ReactNode }) {
  // The app's client, so the global error toast is live and a second toast would show.
  const client = createQueryClient(() => 'error')
  const all = Object.fromEntries(['wardrobe', 'constants', 'common', 'errors'].map((ns) => [ns, catalog(ns)]))
  return (
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={all} onError={() => {}}>
        {children}
      </NextIntlClientProvider>
    </QueryClientProvider>
  )
}

beforeAll(() => {
  // Radix Select calls these on open; jsdom does not implement them.
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  Element.prototype.releasePointerCapture = vi.fn()
})

const item = {
  id: 'i1',
  type: 'shirt',
  subtype: 'oxford',
  name: 'Oxford',
  status: 'ready',
  favorite: false,
  primary_color: 'navy',
  colors: ['navy'],
  tags: {
    colors: ['navy'],
    primary_color: 'navy',
    pattern: 'striped',
    style: ['preppy'],
    season: ['spring'],
    size: 'M',
    logprobs_confidence: 0.66,
  },
  images: [],
  image_url: 'https://example.test/i1.jpg?x=1',
  thumbnail_url: 'https://example.test/i1-thumb.jpg',
  wear_count: 0,
  wears_since_wash: 0,
  effective_wash_interval: 3,
} as unknown as Item

function renderDialog(overrides: Partial<Item> = {}) {
  render(<ItemDetailDialog item={{ ...item, ...overrides } as Item} open onOpenChange={() => {}} />, {
    wrapper: Wrapper,
  })
}

function startEditing() {
  fireEvent.click(screen.getByTitle(labels.actions.editItem))
}

async function save() {
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1))
  const [path, body] = vi.mocked(api.patch).mock.calls[0]
  return { path, body: body as Record<string, unknown> }
}

describe('purchase details', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockResolvedValue([])
    vi.mocked(api.patch).mockReset()
    vi.mocked(api.patch).mockResolvedValue(item)
    vi.mocked(toast.error).mockClear()
  })

  it('shows the price, the date and the secondhand flag', () => {
    renderDialog({ purchase_date: '2024-03-15', purchase_price: '12.50', secondhand: true })
    const bought = new Date(2024, 2, 15).toLocaleDateString('en')
    expect(screen.getByText(`Bought ${bought} · Paid 12.50`)).toBeInTheDocument()
    expect(screen.getByText(labels.view.secondhand)).toBeInTheDocument()
  })

  it('shows the price in the currency picked in Settings', async () => {
    vi.mocked(api.get).mockImplementation(async (path: string) =>
      path === '/users/me/preferences' ? { currency: 'USD' } : []
    )
    renderDialog({ purchase_price: '12.50' })
    expect(await screen.findByText('Paid $12.50')).toBeInTheDocument()
  })

  it('shows nothing for an item without purchase details', () => {
    renderDialog()
    expect(screen.queryByText(/Paid /)).not.toBeInTheDocument()
    expect(screen.queryByText(labels.view.secondhand)).not.toBeInTheDocument()
  })

  it('sends the purchase details that were set', async () => {
    renderDialog()
    startEditing()
    fireEvent.change(screen.getByLabelText(labels.purchaseDate), { target: { value: '2024-03-15' } })
    fireEvent.change(screen.getByLabelText(labels.purchasePrice), { target: { value: '12.5' } })
    fireEvent.click(screen.getByRole('checkbox', { name: labels.secondhand }))

    const { body } = await save()

    expect(body).toEqual({ purchase_date: '2024-03-15', purchase_price: '12.5', secondhand: true })
  })

  it('clears the purchase details with null', async () => {
    renderDialog({ purchase_date: '2024-03-15', purchase_price: '12.50', secondhand: true })
    startEditing()
    fireEvent.change(screen.getByLabelText(labels.purchaseDate), { target: { value: '' } })
    fireEvent.change(screen.getByLabelText(labels.purchasePrice), { target: { value: '' } })
    fireEvent.click(screen.getByRole('checkbox', { name: labels.secondhand }))

    const { body } = await save()

    expect(body).toEqual({ purchase_date: null, purchase_price: null, secondhand: false })
  })

  it('reads a decimal comma', async () => {
    renderDialog()
    startEditing()
    fireEvent.change(screen.getByLabelText(labels.purchasePrice), { target: { value: '12,50' } })

    const { body } = await save()

    expect(body).toEqual({ purchase_price: '12.50' })
  })

  it('keeps the saved date when the new one is half typed', async () => {
    renderDialog({ purchase_date: '2024-03-15' })
    startEditing()
    const input = screen.getByLabelText(labels.purchaseDate)
    fireEvent.change(input, { target: { value: '' } })
    Object.defineProperty(input, 'validity', { value: { badInput: true } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(labels.invalidDate))
    expect(api.patch).not.toHaveBeenCalled()
  })

  it('refuses a price with more than two decimals', async () => {
    renderDialog()
    startEditing()
    fireEvent.change(screen.getByLabelText(labels.purchasePrice), { target: { value: '1.234' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(labels.invalidPrice))
    expect(api.patch).not.toHaveBeenCalled()
  })
})
