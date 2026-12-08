import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AddItemDialog } from '@/components/add-item-dialog'
import { ItemPicker } from '@/components/shared/item-picker'
import { api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))

const dress = {
  id: 'i1',
  type: 'dress',
  name: 'Maxi dress',
  status: 'ready',
  thumbnail_url: '/dress-thumb.jpg',
  image_url: '/dress.jpg',
}

function renderWithClient(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  client.setQueryData(queryKeys.features, {
    background_removal: false,
    max_upload_size_mb: 20,
    ai_ui_enabled: true,
  })
  render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

function expectWholePhoto(photo: HTMLElement) {
  expect(photo).toHaveClass('object-contain')
  expect(photo).not.toHaveClass('object-cover')
}

function choosePhoto(name: string) {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement
  fireEvent.change(input, { target: { files: [new File(['x'], name, { type: 'image/png' })] } })
}

beforeEach(() => {
  vi.mocked(api.get).mockImplementation(async (path: string) =>
    path.startsWith('/items')
      ? { items: [dress], total: 1, page: 1, page_size: 50, has_more: false }
      : [],
  )
  Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:dress'), revokeObjectURL: vi.fn() })
})

describe('item photos show the whole garment', () => {
  it('in the item picker', async () => {
    renderWithClient(<ItemPicker selectedIds={new Set()} onToggle={vi.fn()} />)

    expectWholePhoto(await screen.findByAltText('Maxi dress'))
  })

  it('in the single upload preview', async () => {
    renderWithClient(<AddItemDialog open onOpenChange={() => {}} />)
    choosePhoto('dress.png')

    expectWholePhoto(await screen.findByAltText('previewAlt'))
  })

  it('in the bulk upload previews', async () => {
    renderWithClient(<AddItemDialog open onOpenChange={() => {}} />)
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'bulkUpload' }))
    choosePhoto('dress.png')

    expectWholePhoto(await screen.findByAltText('dress.png'))
  })
})
