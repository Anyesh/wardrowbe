import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import WardrobePage from '@/app/dashboard/wardrobe/page'

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}))

const listed = vi.hoisted(() => ({ items: [] as Array<Record<string, unknown>> }))

vi.mock('@/lib/hooks/use-items', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/hooks/use-items')>()
  const query = { data: undefined, isLoading: false, error: null }
  const mutation = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false }
  return {
    ...actual,
    useItems: () => ({ ...query, data: { items: listed.items, total: listed.items.length } }),
    useItem: () => query,
    useItemTypes: () => query,
    useTaggingProgress: () => query,
    usePhotoJobRefresh: () => undefined,
    useReanalyzeItem: () => mutation,
    useCancelAnalysis: () => mutation,
    useBulkDeleteItems: () => mutation,
    useBulkReanalyzeItems: () => mutation,
    useBulkCancelAnalysis: () => mutation,
    useBulkRotateItems: () => mutation,
    useBulkRemoveBackgroundItems: () => mutation,
    useRemoveBackground: () => mutation,
  }
})

vi.mock('@/lib/hooks/use-user', () => ({ useUserTimezone: () => 'UTC' }))
vi.mock('@/lib/hooks/use-homes', () => ({
  useHomes: () => ({ data: undefined }),
  useHomeName: () => () => '',
  hasSeveralPlaces: () => false,
}))
vi.mock('@/lib/hooks/use-features', () => ({ useAiUiEnabled: () => true }))
vi.mock('@/lib/hooks/use-preferences', () => ({ usePreferences: () => ({ data: undefined }) }))

vi.mock('@/lib/hooks/use-translated-constants', () => ({
  useClothingTypes: () => [],
  useClothingColors: () => [],
  useSubtypeLabel: () => (value: string) => value,
  useTypeLabel: () => (value: string) => value,
}))

vi.mock('@/components/add-item-dialog', () => ({ AddItemDialog: () => null }))
vi.mock('@/components/analysis-queue-panel', () => ({ AnalysisQueuePanel: () => null }))
vi.mock('@/components/item-detail-dialog', () => ({ ItemDetailDialog: () => null }))
vi.mock('@/components/bulk-action-toolbar', () => ({ BulkActionToolbar: () => null }))
vi.mock('@/components/homes/move-items-dialog', () => ({ MoveItemsDialog: () => null }))
vi.mock('@/components/export-dialog', () => ({ ExportDialog: () => null }))

describe('WardrobePage add buttons', () => {
  it('names both the phone and desktop add buttons', () => {
    render(<WardrobePage />)

    expect(screen.getAllByRole('button', { name: 'actions.addItem' })).toHaveLength(2)
  })
})

describe('WardrobePage item card', () => {
  afterEach(() => {
    listed.items = []
  })

  it('shows the whole photo instead of cropping a tall garment', () => {
    listed.items = [
      {
        id: 'i1',
        type: 'dress',
        name: 'Maxi dress',
        status: 'ready',
        processing_kind: null,
        favorite: false,
        needs_wash: false,
        primary_color: 'red',
        colors: ['red'],
        tags: {},
        wear_count: 0,
        last_worn_at: null,
        thumbnail_url: '/dress-thumb.jpg',
        image_url: '/dress.jpg',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ]
    render(<WardrobePage />)

    const photo = screen.getByAltText('Maxi dress')
    expect(photo).toHaveClass('object-contain')
    expect(photo).not.toHaveClass('object-cover')
  })
  it('lets a long name wrap and offers all of it as a tooltip', () => {
    const name = 'Off-the-shoulder ribbed cotton top with long balloon sleeves'
    listed.items = [
      {
        id: 'i1',
        type: 'top',
        name,
        status: 'ready',
        processing_kind: null,
        favorite: false,
        needs_wash: false,
        primary_color: 'purple',
        colors: ['purple'],
        tags: {},
        wear_count: 0,
        last_worn_at: null,
        thumbnail_url: '/top-thumb.jpg',
        image_url: '/top.jpg',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ]
    render(<WardrobePage />)

    const label = screen.getByText(name)
    expect(label).toHaveAttribute('title', name)
    expect(label).toHaveClass('line-clamp-2')
    expect(label).not.toHaveClass('truncate')
  })
})
