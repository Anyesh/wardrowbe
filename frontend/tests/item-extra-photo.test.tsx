import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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

const newPhoto = { id: 'img1', image_url: 'https://example.test/back.jpg', position: 0 }
const withPhoto = { ...item, additional_images: [newPhoto] } as unknown as Item

function dialog(shown: Item) {
  return <ItemDetailDialog item={shown} open onOpenChange={() => {}} />
}

/** Adds a photo to the item, then shows the item as it comes back from the server. */
async function addPhoto({ aiUiEnabled = true, after = withPhoto }: { aiUiEnabled?: boolean; after?: Item } = {}) {
  const view = render(dialog(item), {
    wrapper: ({ children }) => <Wrapper aiUiEnabled={aiUiEnabled}>{children}</Wrapper>,
  })
  fireEvent.click(screen.getByTitle(itemDetail.actions.editItem))
  const inputs = Array.from(document.body.querySelectorAll<HTMLInputElement>('input[type="file"]'))
  // The add-photo input sits in the thumbnail strip, after the replace-photo one.
  const addInput = inputs[inputs.length - 1]
  const back = new File(['back'], 'back.jpg', { type: 'image/jpeg' })
  fireEvent.change(addInput, { target: { files: [back] } })
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
  await act(() => new Promise((settle) => setTimeout(settle, 0)))
  view.rerender(dialog(after))
  return view
}

const offer = () => screen.queryByRole('button', { name: itemDetail.actions.reanalyze })

describe('adding an extra photo', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockImplementation(emptyApiGet)
    vi.mocked(api.post).mockReset()
    vi.mocked(api.post).mockResolvedValue({ status: 'queued', job_id: 'j1' })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify(newPhoto), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('offers, inside the dialog, to re-analyze so the AI sees the new photo', async () => {
    await addPhoto()

    // A modal dialog blocks clicks on everything outside it, a toast included.
    const itemDialog = within(screen.getByRole('dialog'))
    expect(itemDialog.getByText(itemDetail.actions.imageAddedHint)).toBeInTheDocument()
    expect(itemDialog.getByRole('button', { name: itemDetail.actions.reanalyze })).toBeEnabled()
  })

  it('asks before replacing the earlier AI tags, then stops offering', async () => {
    await addPhoto()

    fireEvent.click(offer()!)

    expect(await screen.findByText(itemDetail.replaceAnalysis.title)).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: itemDetail.replaceAnalysis.confirm }))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/items/i1/analyze?replace=true'))
    await waitFor(() => expect(screen.queryByText(itemDetail.actions.imageAddedHint)).toBeNull())
  })

  it('asks to wait while the item is processed, and offers it once that is done', async () => {
    const { rerender } = await addPhoto({ after: { ...withPhoto, status: 'processing' } })

    expect(screen.getByText(itemDetail.actions.imageAddedBusyHint)).toBeInTheDocument()
    expect(offer()).toBeNull()

    rerender(dialog(withPhoto))

    expect(screen.queryByText(itemDetail.actions.imageAddedBusyHint)).toBeNull()
    expect(offer()).toBeEnabled()
  })

  it('keeps offering when the server refuses because the item is busy', async () => {
    vi.mocked(api.post).mockResolvedValue({ status: 'already_queued', job_id: 'j0' })
    await addPhoto()

    fireEvent.click(offer()!)
    fireEvent.click(await screen.findByRole('button', { name: itemDetail.replaceAnalysis.confirm }))

    await waitFor(() => expect(toast.info).toHaveBeenCalledWith(itemDetail.replaceAnalysis.alreadyQueued))
    expect(screen.getByText(itemDetail.actions.imageAddedHint)).toBeInTheDocument()
  })

  it.each([
    ['another item', { ...item, id: 'i2', additional_images: [{ ...newPhoto, id: 'img2' }] } as unknown as Item],
    ['the item without the photo', item],
  ])('does not show the offer on %s', async (_, after) => {
    await addPhoto({ after })

    expect(offer()).toBeNull()
  })

  it('says nothing about the AI when the AI is turned off', async () => {
    await addPhoto({ aiUiEnabled: false })

    expect(screen.queryByText(itemDetail.actions.imageAddedHint)).toBeNull()
    expect(offer()).toBeNull()
  })
})
