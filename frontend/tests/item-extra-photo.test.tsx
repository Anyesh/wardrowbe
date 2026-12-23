import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ItemDetailDialog } from '@/components/item-detail-dialog'
import { emptyApiGet } from './api-mocks'
import { api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import type { Item } from '@/lib/types'
import { toast } from 'sonner'

vi.unmock('next-intl')
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
  getAccessToken: vi.fn(() => null),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

function catalog(namespace: string) {
  return JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
}
const itemDetail = catalog('wardrobe').itemDetail

function Wrapper({ aiUiEnabled, children }: { aiUiEnabled: boolean; children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(queryKeys.features, {
    background_removal: false,
    max_upload_size_mb: 20,
    ai_ui_enabled: aiUiEnabled,
  })
  const all = Object.fromEntries(['wardrobe', 'constants', 'common'].map((ns) => [ns, catalog(ns)]))
  return (
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={all} onError={() => {}}>
        {children}
      </NextIntlClientProvider>
    </QueryClientProvider>
  )
}

const item = {
  id: 'i1',
  type: 'shirt',
  status: 'ready',
  tags: { colors: ['navy'], style: [], season: [] },
  images: [],
  additional_images: [],
  image_url: 'https://example.test/i1.jpg?x=1',
  thumbnail_url: 'https://example.test/i1-thumb.jpg',
  wear_count: 0,
  wears_since_wash: 0,
  effective_wash_interval: 3,
} as unknown as Item

function addPhoto(aiUiEnabled = true) {
  const { container } = render(<ItemDetailDialog item={item} open onOpenChange={() => {}} />, {
    wrapper: ({ children }) => <Wrapper aiUiEnabled={aiUiEnabled}>{children}</Wrapper>,
  })
  fireEvent.click(screen.getByTitle(itemDetail.actions.editItem))
  const inputs = Array.from(document.body.querySelectorAll<HTMLInputElement>('input[type="file"]'))
  // The add-photo input sits in the thumbnail strip, after the replace-photo one.
  const addInput = inputs[inputs.length - 1]
  const back = new File(['back'], 'back.jpg', { type: 'image/jpeg' })
  fireEvent.change(addInput, { target: { files: [back] } })
  return container
}

describe('adding an extra photo', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockImplementation(emptyApiGet)
    vi.mocked(api.post).mockReset()
    vi.mocked(api.post).mockResolvedValue({ status: 'queued', job_id: 'j1' })
    vi.mocked(toast.success).mockClear()
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ id: 'img1', image_url: 'https://example.test/back.jpg', position: 0 }), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('offers to re-analyze so the AI sees the new photo', async () => {
    addPhoto()

    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    const [message, options] = vi.mocked(toast.success).mock.calls[0]
    expect(message).toBe(itemDetail.actions.imageAdded)
    expect(options?.description).toBe(itemDetail.actions.imageAddedHint)
    expect(options?.action).toMatchObject({ label: itemDetail.actions.reanalyze })
  })

  it('asks before replacing the earlier AI tags', async () => {
    addPhoto()
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    // sonner types the action as a button or any ReactNode; this test only needs its click.
    const action = vi.mocked(toast.success).mock.calls[0][1]?.action as unknown as {
      onClick: (event: unknown) => void
    }

    action.onClick({})

    expect(await screen.findByText(itemDetail.replaceAnalysis.title)).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: itemDetail.replaceAnalysis.confirm }))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/items/i1/analyze?replace=true'))
  })

  it('says nothing about the AI when the AI is turned off', async () => {
    addPhoto(false)

    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
    await new Promise((settle) => setTimeout(settle, 0))
    expect(toast.success).not.toHaveBeenCalled()
  })
})
