import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import OutfitsPage from '@/app/dashboard/outfits/page'
import { api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import { useBulkDeleteOutfits } from '@/lib/hooks/use-outfits'

const nav = vi.hoisted(() => ({ params: new URLSearchParams() }))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
  usePathname: () => '/dashboard/outfits',
  useSearchParams: () => nav.params,
}))
vi.mock('@/lib/api', () => ({
  api: { get: vi.fn(), post: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('@/lib/hooks/use-features', () => ({ useAiUiEnabled: () => true }))
vi.mock('@/components/outfits/outfit-card', () => ({
  OutfitCard: ({ outfit }: { outfit: { id: string } }) => <div>{outfit.id}</div>,
}))

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  client.setQueryData(['user-profile'], { timezone: 'UTC' })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  Element.prototype.releasePointerCapture = vi.fn()
})

afterEach(() => {
  vi.mocked(api.get).mockReset()
  vi.mocked(api.post).mockReset()
  nav.params = new URLSearchParams()
})

describe('outfits load more', () => {
  it('keeps the first page and appends the second', async () => {
    vi.mocked(api.get).mockImplementation(async (_path, options) => {
      const params = (options as { params: Record<string, string> }).params
      const page = Number(params.page)
      if (params.is_lookbook) {
        return { outfits: [], total: 1, page: 1, page_size: 1, has_more: false }
      }
      return {
        outfits: [{ id: `outfit-page-${page}` }],
        total: 2,
        page,
        page_size: 1,
        has_more: page === 1,
      }
    })

    render(<OutfitsPage />, { wrapper })

    expect(await screen.findByText('outfit-page-1')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'loadMore' }))

    expect(await screen.findByText('outfit-page-2')).toBeInTheDocument()
    expect(screen.getByText('outfit-page-1')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'loadMore' })).not.toBeInTheDocument()
  })
})

describe('kiosk button', () => {
  it('opens the kiosk from the outfits page', () => {
    vi.mocked(api.get).mockResolvedValue({ outfits: [], total: 0, page: 1, page_size: 1, has_more: false })
    render(<OutfitsPage />, { wrapper })
    expect(screen.getByRole('link', { name: 'enter' })).toHaveAttribute('href', '/kiosk')
  })
})

describe('bulk outfit delete', () => {
  it('removes the deleted outfits from every loaded page of the infinite list', async () => {
    vi.mocked(api.post).mockResolvedValue({ deleted: 1 })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const key = queryKeys.outfits.infinite({}, 1)
    client.setQueryData(key, {
      pages: [
        { outfits: [{ id: 'a' }], total: 2, page: 1, page_size: 1, has_more: true },
        { outfits: [{ id: 'b' }], total: 2, page: 2, page_size: 1, has_more: false },
      ],
      pageParams: [1, 2],
    })
    const { result } = renderHook(useBulkDeleteOutfits, {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })

    await act(() => result.current.mutateAsync({ outfit_ids: ['b'] }))

    const data = client.getQueryData<{ pages: { outfits: { id: string }[]; total: number }[] }>(key)
    expect(data?.pages.map((page) => page.outfits.map((outfit) => outfit.id))).toEqual([['a'], []])
    expect(data?.pages[0].total).toBe(1)
  })
})

describe('bulk outfit delete select-all', () => {
  it('follows the cursor until the server reports no more batches', async () => {
    vi.mocked(api.post)
      .mockResolvedValueOnce({ deleted: 2, failed: 0, errors: [], has_more: true, next_cursor: 'c1' })
      .mockResolvedValueOnce({ deleted: 1, failed: 0, errors: [], has_more: false, next_cursor: null })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(useBulkDeleteOutfits, {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })
    const params = { select_all: true, filters: { status: 'accepted' as const } }

    const response = await act(() => result.current.mutateAsync(params))

    expect(vi.mocked(api.post).mock.calls).toEqual([
      ['/outfits/bulk/delete', params],
      ['/outfits/bulk/delete', { ...params, after_id: 'c1' }],
    ])
    expect(response.deleted).toBe(3)
  })
})

describe('outfit search', () => {
  it('sends the occasions whose label contains the term alongside it', async () => {
    nav.params = new URLSearchParams('filter=my-looks')
    vi.mocked(api.get).mockResolvedValue({
      outfits: [],
      total: 0,
      page: 1,
      page_size: 1,
      has_more: false,
    })

    render(<OutfitsPage />, { wrapper })
    fireEvent.change(screen.getByPlaceholderText('search'), { target: { value: 'Lounge' } })

    await waitFor(() =>
      expect(api.get).toHaveBeenCalledWith('/outfits', {
        params: expect.objectContaining({ search: 'Lounge', occasions: 'lounge' }),
      }),
    )
  })
})

describe('worn filter', () => {
  it('asks for outfits with a wear date, whatever their status', async () => {
    nav.params = new URLSearchParams('filter=worn')
    vi.mocked(api.get).mockResolvedValue({
      outfits: [],
      total: 0,
      page: 1,
      page_size: 1,
      has_more: false,
    })

    render(<OutfitsPage />, { wrapper })

    await waitFor(() => expect(api.get).toHaveBeenCalled())
    const params = vi.mocked(api.get).mock.calls[0][1]?.params
    expect(params).toEqual(expect.objectContaining({ worn: 'true', is_lookbook: 'false' }))
    expect(params).not.toHaveProperty('status')
  })
})

describe('lookbook not-worn filter', () => {
  it('asks for lookbook outfits never worn', async () => {
    nav.params = new URLSearchParams('filter=my-looks')
    vi.mocked(api.get).mockResolvedValue({
      outfits: [],
      total: 0,
      page: 1,
      page_size: 1,
      has_more: false,
    })

    render(<OutfitsPage />, { wrapper })
    const toggle = screen.getByRole('button', { name: 'filters.notWorn' })
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(toggle)

    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await waitFor(() =>
      expect(api.get).toHaveBeenCalledWith('/outfits', {
        params: expect.objectContaining({ is_lookbook: 'true', not_worn: 'true' }),
      }),
    )
  })

  it('is offered only in the lookbook', () => {
    nav.params = new URLSearchParams('filter=worn')
    vi.mocked(api.get).mockResolvedValue({
      outfits: [],
      total: 0,
      page: 1,
      page_size: 1,
      has_more: false,
    })

    render(<OutfitsPage />, { wrapper })

    expect(screen.queryByRole('button', { name: 'filters.notWorn' })).not.toBeInTheDocument()
  })
})

describe('lookbook wear sort', () => {
  const emptyList = { outfits: [], total: 0, page: 1, page_size: 1, has_more: false }

  it('sends the chosen sort with the list request', async () => {
    nav.params = new URLSearchParams('filter=my-looks')
    vi.mocked(api.get).mockResolvedValue(emptyList)

    render(<OutfitsPage />, { wrapper })
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'sort.label' }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('option', { name: 'sort.leastWorn' }))

    await waitFor(() =>
      expect(api.get).toHaveBeenCalledWith('/outfits', {
        params: expect.objectContaining({ is_lookbook: 'true', sort_by: 'least_worn' }),
      }),
    )
  })

  it('sends no sort until one is chosen', async () => {
    nav.params = new URLSearchParams('filter=my-looks')
    vi.mocked(api.get).mockResolvedValue(emptyList)

    render(<OutfitsPage />, { wrapper })
    await waitFor(() => expect(api.get).toHaveBeenCalled())

    const firstParams = (vi.mocked(api.get).mock.calls[0][1] as { params: Record<string, string> })
      .params
    expect(firstParams).not.toHaveProperty('sort_by')
  })

  it('is offered only in the lookbook', () => {
    nav.params = new URLSearchParams('filter=worn')
    vi.mocked(api.get).mockResolvedValue(emptyList)

    render(<OutfitsPage />, { wrapper })

    expect(screen.queryByRole('combobox', { name: 'sort.label' })).not.toBeInTheDocument()
  })
})
