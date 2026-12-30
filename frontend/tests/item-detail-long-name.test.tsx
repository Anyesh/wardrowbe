import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ItemDetailDialog } from '@/components/item-detail-dialog'
import { emptyApiGet } from './api-mocks'
import { api } from '@/lib/api'
import type { Item } from '@/lib/types'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))

const name = 'Off-the-shoulder ribbed cotton top with long balloon sleeves'
const item = {
  id: 'i1',
  type: 'shirt',
  name,
  status: 'ready',
  processing_kind: null,
  tags: { colors: ['navy'], style: [], season: [] },
  images: [],
  image_url: 'https://example.test/i1.jpg?x=1',
  thumbnail_url: 'https://example.test/i1-thumb.jpg',
  wear_count: 0,
  wears_since_wash: 0,
  effective_wash_interval: 3,
} as unknown as Item

beforeEach(() => {
  vi.mocked(api.get).mockReset()
  vi.mocked(api.get).mockImplementation(emptyApiGet)
})

describe('a long name in the item dialog', () => {
  it('is on a line of its own with only the close button, and is not cut', () => {
    const onOpenChange = vi.fn()
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ItemDetailDialog item={item} open onOpenChange={onOpenChange} />
      </QueryClientProvider>
    )

    const title = screen.getByRole('heading', { name })
    expect(title).not.toHaveClass('truncate')

    const line = title.parentElement!
    const close = screen.getByRole('button', { name: 'close' })
    expect(line).toContainElement(close)
    expect(line).not.toContainElement(screen.getByRole('button', { name: 'actions.editItem' }))

    fireEvent.click(close)
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })
})
