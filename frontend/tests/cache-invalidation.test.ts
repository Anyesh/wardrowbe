import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import {
  invalidateEveryItemWearCache,
  invalidateItemCaches,
  invalidateItemWearCaches,
  invalidatePrimaryImageQueries,
} from '@/lib/hooks/cache-invalidation'
import {
  useAddItemImage,
  useArchiveItem,
  useBulkCancelAnalysis,
  useBulkCreateItems,
  useBulkDeleteItems,
  useBulkReanalyzeItems,
  useBulkRemoveBackgroundItems,
  useBulkRotateItems,
  useCancelAnalysis,
  useCreateItem,
  useDeleteItem,
  useDeleteItemImage,
  useLogWash,
  useLogWear,
  useReanalyzeItem,
  useRemoveBackground,
  useReplaceItemImage,
  useRestoreOriginal,
  useRotateImage,
  useSetPrimaryImage,
  useUpdateItem,
} from '@/lib/hooks/use-items'
import {
  useAcceptOutfit,
  useBulkDeleteOutfits,
  useDeleteOutfit,
  useRejectOutfit,
  useSubmitFeedback,
} from '@/lib/hooks/use-outfits'
import { useSplitItem } from '@/lib/hooks/use-split'
import {
  useCreateStudioOutfit,
  useCreateWoreInstead,
  usePatchOutfit,
  useWearToday,
} from '@/lib/hooks/use-studio'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

async function invalidatedKeys<V>(
  useHook: () => { mutateAsync: (vars: V) => Promise<unknown> },
  vars: V,
) {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  const spy = vi.spyOn(queryClient, 'invalidateQueries')
  const wrapper = ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client: queryClient }, children)
  const { result } = renderHook(useHook, { wrapper })
  await act(() => result.current.mutateAsync(vars))
  return spy.mock.calls.map(([filters]) => filters?.queryKey)
}

const ITEM_LIST = [['items'], ['analytics']]
const ITEM_ONLY = [...ITEM_LIST, ['item', 'i1']]
const ITEM_DELETED = [
  ...ITEM_LIST,
  ['item-types'],
  ['outfits'],
  ['outfit'],
  ['calendarOutfits'],
  ['pendingOutfits'],
  ['pairings'],
  ['learning'],
]
const PHOTO_CHANGE = [
  ...ITEM_ONLY,
  ['outfits'],
  ['outfit'],
  ['calendarOutfits'],
  ['pendingOutfits'],
  ['familyOutfits'],
  ['pairings'],
  ['learning'],
  ['analytics'],
  ['wear-history'],
]
const OUTFIT_LISTS = [
  ['outfits'],
  ['calendarOutfits'],
  ['pendingOutfits'],
  ['analytics'],
  ['pairings'],
]
const ITEM_WEAR = [...ITEM_ONLY, ['wear-stats', 'i1'], ['wear-history', 'i1']]
const EVERY_ITEM_WEAR = [['items'], ['item'], ['wear-stats'], ['wear-history'], ['analytics']]
const OUTFIT_AND_LISTS = [
  ['outfits'],
  ['outfit', 'o1'],
  ['calendarOutfits'],
  ['pendingOutfits'],
  ['analytics'],
  ['pairings'],
]

describe('mutation cache invalidation', () => {
  const file = new File(['x'], 'x.jpg', { type: 'image/jpeg' })

  beforeEach(() => {
    vi.mocked(fetch).mockResolvedValue({ ok: true, json: async () => ({}) } as Response)
  })

  it.each([
    ['useUpdateItem', () => invalidatedKeys(useUpdateItem, { id: 'i1', data: {} }), ITEM_ONLY],
    ['useCreateItem', () => invalidatedKeys(useCreateItem, new FormData()), ITEM_LIST],
    ['useDeleteItem', () => invalidatedKeys(useDeleteItem, 'i1'), ITEM_DELETED],
    [
      'useSplitItem',
      () => invalidatedKeys(useSplitItem, { itemId: 'i1', boxes: [] }),
      [...PHOTO_CHANGE, ['tagging-progress']],
    ],
    ['useArchiveItem', () => invalidatedKeys(useArchiveItem, { id: 'i1' }), ITEM_ONLY],
    ['useReanalyzeItem', () => invalidatedKeys(useReanalyzeItem, 'i1'), ITEM_ONLY],
    [
      'useReanalyzeItem (replace)',
      () => invalidatedKeys(useReanalyzeItem, { id: 'i1', replace: true }),
      ITEM_ONLY,
    ],
    ['useCancelAnalysis', () => invalidatedKeys(useCancelAnalysis, 'i1'), ITEM_ONLY],
    [
      'useBulkDeleteItems',
      () => invalidatedKeys(useBulkDeleteItems, { item_ids: ['i1'] }),
      ITEM_DELETED,
    ],
    [
      'useBulkReanalyzeItems',
      () => invalidatedKeys(useBulkReanalyzeItems, { item_ids: ['i1'] }),
      ITEM_LIST,
    ],
    [
      'useBulkCancelAnalysis',
      () => invalidatedKeys(useBulkCancelAnalysis, { item_ids: ['i1'] }),
      [...ITEM_LIST, ['tagging-progress']],
    ],
    [
      'useBulkRotateItems',
      () => invalidatedKeys(useBulkRotateItems, { item_ids: ['i1'], direction: 'cw' as const }),
      ITEM_LIST,
    ],
    [
      'useBulkRemoveBackgroundItems',
      () => invalidatedKeys(useBulkRemoveBackgroundItems, { item_ids: ['i1'] }),
      ITEM_LIST,
    ],
    ['useBulkCreateItems', () => invalidatedKeys(useBulkCreateItems, { files: [] }), ITEM_LIST],
    ['useLogWear', () => invalidatedKeys(useLogWear, { id: 'i1' }), ITEM_WEAR],
    ['useAddItemImage', () => invalidatedKeys(useAddItemImage, { itemId: 'i1', file }), ITEM_ONLY],
    [
      'useDeleteItemImage',
      () => invalidatedKeys(useDeleteItemImage, { itemId: 'i1', imageId: 'm1' }),
      ITEM_ONLY,
    ],
    [
      'useSetPrimaryImage',
      () => invalidatedKeys(useSetPrimaryImage, { itemId: 'i1', imageId: 'm1' }),
      PHOTO_CHANGE,
    ],
    [
      'useLogWash',
      () => invalidatedKeys(useLogWash, { id: 'i1' }),
      [...ITEM_ONLY, ['wash-history', 'i1']],
    ],
    ['useRemoveBackground', () => invalidatedKeys(useRemoveBackground, { id: 'i1' }), ITEM_ONLY],
    ['useRestoreOriginal', () => invalidatedKeys(useRestoreOriginal, 'i1'), PHOTO_CHANGE],
    [
      'useReplaceItemImage',
      () => invalidatedKeys(useReplaceItemImage, { itemId: 'i1', file }),
      PHOTO_CHANGE,
    ],
    [
      'useRotateImage',
      () => invalidatedKeys(useRotateImage, { id: 'i1', direction: 'cw' as const }),
      PHOTO_CHANGE,
    ],
    ['useAcceptOutfit', () => invalidatedKeys(useAcceptOutfit, 'o1'), OUTFIT_AND_LISTS],
    ['useRejectOutfit', () => invalidatedKeys(useRejectOutfit, 'o1'), OUTFIT_AND_LISTS],
    [
      'useSubmitFeedback',
      () => invalidatedKeys(useSubmitFeedback, { outfitId: 'o1', feedback: {} }),
      OUTFIT_AND_LISTS,
    ],
    [
      'useSubmitFeedback (worn)',
      () => invalidatedKeys(useSubmitFeedback, { outfitId: 'o1', feedback: { worn: true } }),
      [...OUTFIT_AND_LISTS, ...EVERY_ITEM_WEAR],
    ],
    [
      "useSubmitFeedback (didn't wear)",
      () =>
        invalidatedKeys(useSubmitFeedback, { outfitId: 'o1', feedback: { actually_worn: false } }),
      [...OUTFIT_AND_LISTS, ...EVERY_ITEM_WEAR],
    ],
    [
      'useCreateStudioOutfit',
      () => invalidatedKeys(useCreateStudioOutfit, { items: ['i1'], occasion: 'casual' }),
      [['outfits'], ['analytics'], ['learning']],
    ],
    [
      'useCreateStudioOutfit (worn)',
      () =>
        invalidatedKeys(useCreateStudioOutfit, {
          items: ['i1'],
          occasion: 'casual',
          mark_worn: true,
        }),
      [['outfits'], ['analytics'], ['learning'], ...EVERY_ITEM_WEAR],
    ],
    [
      'useCreateWoreInstead',
      () => invalidatedKeys(() => useCreateWoreInstead('o1'), { items: ['i1'] }),
      [
        ['outfits'],
        ['outfit', 'o1'],
        ['pendingOutfits'],
        ['calendarOutfits'],
        ['learning'],
        ...EVERY_ITEM_WEAR,
      ],
    ],
    [
      'useWearToday',
      () => invalidatedKeys(() => useWearToday('o1'), {}),
      [['outfits'], ['calendarOutfits'], ...EVERY_ITEM_WEAR],
    ],
    [
      'usePatchOutfit',
      () => invalidatedKeys(usePatchOutfit, { id: 'o1', payload: { items: ['i1', 'i2'] } }),
      [['outfit', 'o1'], ['outfits'], ['pairings']],
    ],
    ['useDeleteOutfit', () => invalidatedKeys(useDeleteOutfit, 'o1'), OUTFIT_LISTS],
    [
      'useBulkDeleteOutfits',
      () => invalidatedKeys(useBulkDeleteOutfits, { outfit_ids: ['o1'] }),
      OUTFIT_LISTS,
    ],
  ])('%s invalidates the same keys', async (_name, run, expected) => {
    expect(await run()).toEqual(expected)
  })
})

describe('item cache helpers', () => {
  function keysInvalidatedBy(run: (queryClient: QueryClient) => void) {
    const queryClient = new QueryClient()
    const spy = vi.spyOn(queryClient, 'invalidateQueries')
    run(queryClient)
    return spy.mock.calls.map(([filters]) => filters?.queryKey)
  }

  it.each([
    ['invalidateItemCaches', (qc: QueryClient) => invalidateItemCaches(qc, 'i1'), ITEM_ONLY],
    ['invalidateItemWearCaches', (qc: QueryClient) => invalidateItemWearCaches(qc, 'i1'), ITEM_WEAR],
    ['invalidateEveryItemWearCache', invalidateEveryItemWearCache, EVERY_ITEM_WEAR],
    [
      'invalidatePrimaryImageQueries',
      (qc: QueryClient) => invalidatePrimaryImageQueries(qc, 'i1'),
      PHOTO_CHANGE,
    ],
  ])('%s refreshes analytics with the item caches', (_name, run, expected) => {
    expect(keysInvalidatedBy(run)).toEqual(expected)
  })
})
