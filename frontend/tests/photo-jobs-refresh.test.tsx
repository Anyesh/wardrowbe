import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import { useTaggingProgress } from '@/lib/hooks/use-items'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn() },
  getAccessToken: vi.fn(() => null),
}))

const progress = (processing: number) => ({
  processing,
  queued: processing,
  analyzing: 0,
  failed: 0,
  completed: 0,
  total: 3,
  batch_total: 0,
  batch_completed: 0,
  batch_failed: 0,
  current: [],
})

function setup() {
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const keys = () => invalidate.mock.calls.map(([filters]) => filters?.queryKey)
  const refetch = () => act(() => client.refetchQueries({ queryKey: queryKeys.taggingProgress }))
  return { client, wrapper, keys, refetch }
}

describe('photo caches when queued photo jobs finish', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
  })

  it('refreshes outfit and pairing caches when the observed processing count drops to zero', async () => {
    vi.mocked(api.get).mockResolvedValueOnce(progress(2)).mockResolvedValueOnce(progress(0))
    const { wrapper, keys, refetch } = setup()
    const { result } = renderHook(() => useTaggingProgress(), { wrapper })
    await waitFor(() => expect(result.current.data?.processing).toBe(2))
    expect(keys()).not.toContainEqual(queryKeys.outfits.all)

    await refetch()

    await waitFor(() => expect(result.current.data?.processing).toBe(0))
    expect(keys()).toContainEqual(queryKeys.outfits.all)
    expect(keys()).toContainEqual(queryKeys.pairings.all)
    expect(keys()).toContainEqual(queryKeys.calendarOutfits.all)
    expect(keys()).toContainEqual(queryKeys.pendingOutfits.all)
  })

  it('leaves the caches alone while jobs keep running or when nothing ever ran', async () => {
    vi.mocked(api.get)
      .mockResolvedValueOnce(progress(0))
      .mockResolvedValueOnce(progress(2))
      .mockResolvedValueOnce(progress(1))
    const { wrapper, keys, refetch } = setup()
    const { result } = renderHook(() => useTaggingProgress(), { wrapper })
    await waitFor(() => expect(result.current.data?.processing).toBe(0))
    await refetch()
    await waitFor(() => expect(result.current.data?.processing).toBe(2))
    await refetch()
    await waitFor(() => expect(result.current.data?.processing).toBe(1))

    expect(keys()).not.toContainEqual(queryKeys.outfits.all)
    expect(keys()).not.toContainEqual(queryKeys.pairings.all)
  })
})
