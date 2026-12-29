import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, renderHook, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { OutfitHistoryCard } from '@/components/outfit-history-card'
import { ApiError, api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import { useAcceptOutfit, usePendingOutfits, useRejectOutfit } from '@/lib/hooks/use-outfits'
import type { Outfit } from '@/lib/types'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('next/image', () => ({ default: () => null }))

function outfit(overrides: Partial<Outfit>): Outfit {
  return {
    id: 'o1',
    occasion: 'casual',
    scheduled_for: '2026-12-09',
    status: 'pending',
    name: null,
    replaces_outfit_id: null,
    cloned_from_outfit_id: null,
    source: 'on_demand',
    reasoning: null,
    style_notes: null,
    season: null,
    formality: null,
    palette: null,
    notes: null,
    highlights: null,
    weather: null,
    items: [],
    feedback: null,
    family_ratings: null,
    family_rating_average: null,
    family_rating_count: null,
    is_starter_suggestion: false,
    created_at: '2026-12-09T08:00:00Z',
    ...overrides,
  }
}

const worn = {
  rating: null,
  comment: null,
  worn_at: '2026-12-09',
  actually_worn: null,
  wore_instead_items: null,
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

function renderCard(o: Outfit) {
  render(<OutfitHistoryCard outfit={o} onFeedback={() => {}} />, { wrapper })
}

describe('OutfitHistoryCard', () => {
  it('shows a studio outfit worn today as worn, with no accept or dismiss', () => {
    renderCard(outfit({ source: 'manual', feedback: worn }))

    expect(screen.queryByRole('button', { name: /accept/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /dismiss/ })).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'worn' })).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: 'pending' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /rate/ })).toBeInTheDocument()
  })

  it('offers no accept or dismiss on a studio outfit planned for a day', () => {
    renderCard(outfit({ source: 'manual' }))

    expect(screen.queryByRole('button', { name: /accept/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /dismiss/ })).not.toBeInTheDocument()
  })

  it('shows a studio outfit answered as not worn without the worn status', () => {
    renderCard(outfit({ source: 'manual', feedback: { ...worn, actually_worn: false } }))

    expect(screen.queryByRole('img', { name: 'worn' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /rate/ })).not.toBeInTheDocument()
  })

  it('stops asking to accept or dismiss a suggestion once it was worn', () => {
    renderCard(outfit({ source: 'external', feedback: worn }))

    expect(screen.queryByRole('button', { name: /accept/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /dismiss/ })).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'worn' })).toBeInTheDocument()
  })

  it('still asks to accept or dismiss a pending suggestion', () => {
    renderCard(outfit({ source: 'on_demand' }))

    expect(screen.getByRole('button', { name: /accept/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /dismiss/ })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'pending' })).toBeInTheDocument()
  })
})

describe('usePendingOutfits', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockResolvedValue({
      outfits: [],
      total: 0,
      page: 1,
      page_size: 2,
    })
  })

  it('asks only for unworn suggestions, never studio outfits', async () => {
    renderHook(() => usePendingOutfits(2), { wrapper })

    await waitFor(() => expect(api.get).toHaveBeenCalled())
    const params = vi.mocked(api.get).mock.lastCall?.[1]?.params as Record<string, string>
    expect(params.status).toBe('pending')
    expect(params.worn).toBe('false')
    expect(params.source.split(',').sort()).toEqual(['external', 'on_demand', 'pairing', 'scheduled'])
  })
})

describe.each([
  ['accept', useAcceptOutfit],
  ['reject', useRejectOutfit],
])('%s outfit mutation', (_, useMutationHook) => {
  it('refetches the outfit caches when the server refuses with a conflict', async () => {
    vi.mocked(api.post).mockRejectedValue(
      new ApiError('conflict', 409, { detail: 'conflict', error_code: 'OUTFIT_NOT_AWAITING_RESPONSE' }),
    )
    const client = new QueryClient()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    const { result } = renderHook(() => useMutationHook(), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })

    await expect(result.current.mutateAsync('o1')).rejects.toBeInstanceOf(ApiError)

    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
    expect(keys).toContainEqual(queryKeys.outfits.all)
    expect(keys).toContainEqual(queryKeys.outfit('o1'))
    expect(keys).toContainEqual(queryKeys.pendingOutfits.all)
  })
})
