import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ItemPicker } from '@/components/shared/item-picker'
import { api } from '@/lib/api'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))

function renderPicker(items: object[]) {
  vi.mocked(api.get).mockResolvedValue({
    items,
    total: items.length,
    page: 1,
    page_size: 50,
    has_more: false,
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ItemPicker selectedIds={new Set()} onToggle={vi.fn()} />
    </QueryClientProvider>,
  )
}

describe('ItemPicker', () => {
  it('leaves out items an outfit would refuse: still analysed, or failed', async () => {
    renderPicker([
      { id: 'i1', type: 'shirt', name: 'Linen shirt', status: 'ready' },
      { id: 'i2', type: 'shirt', name: 'New shirt', status: 'processing', processing_kind: null },
      { id: 'i3', type: 'shirt', name: 'Broken shirt', status: 'error' },
    ])

    await screen.findByText('Linen shirt')
    expect(screen.queryByText('New shirt')).toBeNull()
    expect(screen.queryByText('Broken shirt')).toBeNull()
    expect(screen.getByText('showingAll')).toBeTruthy()
  })

  it('keeps an item whose photo is being updated in view, but not selectable', async () => {
    renderPicker([
      {
        id: 'i1',
        type: 'sweatshirt',
        name: 'Pink sweatshirt',
        status: 'processing',
        processing_kind: 'background_removal',
      },
    ])

    const tile = (await screen.findByText('Pink sweatshirt')).closest('button')!
    expect(tile).toBeDisabled()
    expect(tile).toHaveAttribute('aria-busy', 'true')
  })
})

describe('ItemPicker paging', () => {
  it('loads the next page by itself when a page holds nothing to show', async () => {
    const analysing = Array.from({ length: 3 }, (_, i) => ({
      id: `p${i}`,
      type: 'shirt',
      name: `New shirt ${i}`,
      status: 'processing',
      processing_kind: null,
    }))
    vi.mocked(api.get).mockImplementation(async (_path: string, options?: unknown) => {
      const page = (options as { params: { page: string } }).params.page
      return page === '1'
        ? { items: analysing, total: 4, page: 1, page_size: 3, has_more: true }
        : {
            items: [{ id: 'r1', type: 'shirt', name: 'Linen shirt', status: 'ready' }],
            total: 4,
            page: 2,
            page_size: 3,
            has_more: false,
          }
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <ItemPicker selectedIds={new Set()} onToggle={vi.fn()} />
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Linen shirt')).toBeTruthy()
  })
})
