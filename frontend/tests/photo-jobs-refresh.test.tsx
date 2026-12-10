import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import { useItems, usePhotoJobRefresh } from '@/lib/hooks/use-items'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn() },
  getAccessToken: vi.fn(() => null),
}))

const listItem = (status: string, processing_kind: string | null) => ({
  id: 'i1',
  user_id: 'u1',
  type: 'shirt',
  status,
  processing_kind,
  image_path: 'u1/i1.jpg',
  thumbnail_path: 'u1/i1-thumb.jpg',
  tags: {},
  colors: [],
  style: [],
  season: [],
  ai_processed: status === 'ready',
  tagging_status: 'pending',
  wear_count: 0,
})

const listResponse = (...items: ReturnType<typeof listItem>[]) => ({
  items,
  total: items.length,
  page: 1,
  page_size: 20,
  has_more: false,
})

const PHOTO_VIEW_KEYS = [
  queryKeys.outfits.all,
  queryKeys.pairings.all,
  queryKeys.calendarOutfits.all,
  queryKeys.pendingOutfits.all,
]

function setup() {
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const timesInvalidated = (key: readonly unknown[]) =>
    invalidate.mock.calls.filter(([filters]) => JSON.stringify(filters?.queryKey) === JSON.stringify(key)).length
  const refetch = () => act(() => client.refetchQueries({ queryKey: queryKeys.items.all }))
  const hook = renderHook(
    () => {
      const query = useItems({}, 1, 20)
      usePhotoJobRefresh(query.data?.items)
      return query
    },
    { wrapper }
  )
  return { ...hook, timesInvalidated, refetch }
}

describe('refreshing photo views when a listed photo job finishes', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
  })

  it.each(['background_removal', 'rotate'])(
    'invalidates the outfit and pairing views once when a %s item becomes ready',
    async (kind) => {
      vi.mocked(api.get)
        .mockResolvedValueOnce(listResponse(listItem('processing', kind)))
        .mockResolvedValueOnce(listResponse(listItem('ready', null)))
        .mockResolvedValueOnce(listResponse(listItem('ready', null)))
      const { result, timesInvalidated, refetch } = setup()
      await waitFor(() => expect(result.current.data?.items[0].status).toBe('processing'))
      for (const key of PHOTO_VIEW_KEYS) expect(timesInvalidated(key)).toBe(0)

      await refetch()
      await waitFor(() => expect(result.current.data?.items[0].status).toBe('ready'))
      await refetch()

      for (const key of PHOTO_VIEW_KEYS) expect(timesInvalidated(key)).toBe(1)
    }
  )

  it('leaves the views alone while the item stays processing', async () => {
    vi.mocked(api.get)
      .mockResolvedValueOnce(listResponse(listItem('processing', 'background_removal')))
      .mockResolvedValueOnce(listResponse(listItem('processing', 'background_removal')))
    const { result, timesInvalidated, refetch } = setup()
    await waitFor(() => expect(result.current.data?.items[0].status).toBe('processing'))
    await refetch()

    for (const key of PHOTO_VIEW_KEYS) expect(timesInvalidated(key)).toBe(0)
  })

  it('leaves the views alone when nothing was processing', async () => {
    vi.mocked(api.get)
      .mockResolvedValueOnce(listResponse(listItem('ready', null)))
      .mockResolvedValueOnce(listResponse(listItem('ready', null)))
    const { result, timesInvalidated, refetch } = setup()
    await waitFor(() => expect(result.current.data?.items[0].status).toBe('ready'))
    await refetch()

    for (const key of PHOTO_VIEW_KEYS) expect(timesInvalidated(key)).toBe(0)
  })

  it('ignores an item that finishes a tagging analysis', async () => {
    vi.mocked(api.get)
      .mockResolvedValueOnce(listResponse(listItem('processing', null)))
      .mockResolvedValueOnce(listResponse(listItem('ready', null)))
    const { result, timesInvalidated, refetch } = setup()
    await waitFor(() => expect(result.current.data?.items[0].status).toBe('processing'))
    await refetch()
    await waitFor(() => expect(result.current.data?.items[0].status).toBe('ready'))

    for (const key of PHOTO_VIEW_KEYS) expect(timesInvalidated(key)).toBe(0)
  })
})
