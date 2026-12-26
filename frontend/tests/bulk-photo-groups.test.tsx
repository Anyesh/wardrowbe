import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AddItemDialog } from '@/components/add-item-dialog'
import { queryKeys } from '@/lib/hooks/query-keys'
import { enqueueFiles } from '@/lib/upload-queue'

vi.unmock('next-intl')
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } }))
vi.mock('@/lib/upload-queue', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/upload-queue')>()),
  enqueueFiles: vi.fn(),
}))
vi.mock('@/lib/upload-manager', () => ({ startDrain: vi.fn() }))

function catalog(namespace: string) {
  return JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
}
const labels = catalog('wardrobe').addItem.bulk.groups

function openBulkTab(names: string[], aiUiEnabled = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(queryKeys.features, { background_removal: false, max_upload_size_mb: 20, ai_ui_enabled: aiUiEnabled })
  const messages = Object.fromEntries(['wardrobe', 'constants', 'common', 'errors'].map((ns) => [ns, catalog(ns)]))
  render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={messages} onError={() => {}}>
        <AddItemDialog open onOpenChange={() => {}} />
      </NextIntlClientProvider>
    </QueryClientProvider>
  )
  fireEvent.mouseDown(screen.getByRole('tab', { name: 'Bulk Upload' }))
  const input = document.querySelector('input[type="file"]')!
  const files = names.map((name) => new File([name], `${name}.jpg`, { type: 'image/jpeg' }))
  fireEvent.change(input, { target: { files } })
  return screen.findByAltText(`${names[0]}.jpg`)
}

const tap = (...names: string[]) => names.forEach((name) => fireEvent.click(screen.getByAltText(`${name}.jpg`)))
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const shown = () =>
  screen.getAllByRole('listitem').map((item) =>
    within(item).getAllByRole('img').map((img) => img.getAttribute('alt')!.replace('.jpg', ''))
  )

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => 'blob:preview')
  URL.revokeObjectURL = vi.fn()
  vi.mocked(enqueueFiles).mockReset().mockImplementation(async (files) => ({ staged: files.map((f) => f.name), unprotected: [] }))
  vi.stubGlobal('fetch', vi.fn())
  Object.values(toast).forEach((fn) => vi.mocked(fn as () => void).mockClear())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('grouping the photos of a bulk upload', () => {
  it('starts with one item per photo and uploads them ungrouped', async () => {
    await openBulkTab(['a', 'b'])

    expect(shown()).toEqual([['a'], ['b']])
    press('Upload 2 Items')

    await waitFor(() => expect(enqueueFiles).toHaveBeenCalled())
    expect(vi.mocked(enqueueFiles).mock.calls[0][2]).toEqual([undefined, undefined])
  })

  it('merges tapped photos and uploads them under one key, main photo first', async () => {
    await openBulkTab(['a', 'b', 'c'])
    tap('a', 'c')
    press(labels.merge)
    expect(shown()).toEqual([['a', 'c'], ['b']])
    tap('c')
    press(labels.setMain)
    expect(shown()).toEqual([['c', 'a'], ['b']])

    press('Upload 2 Items')

    await waitFor(() => expect(enqueueFiles).toHaveBeenCalled())
    const [files, , keys] = vi.mocked(enqueueFiles).mock.calls[0]
    expect(files.map((f) => f.name)).toEqual(['c.jpg', 'a.jpg', 'b.jpg'])
    expect(keys![0]).toBeTruthy()
    expect(keys![1]).toBe(keys![0])
    expect(keys![2]).toBeUndefined()
  })

  it('separates and removes photos', async () => {
    await openBulkTab(['a', 'b', 'c'])
    tap('a', 'b', 'c')
    press(labels.merge)
    tap('b')
    press(labels.separate)
    expect(shown()).toEqual([['a', 'c'], ['b']])
    tap('a')
    press(labels.remove)

    expect(shown()).toEqual([['c'], ['b']])
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: 'Upload 2 Items' })).toBeEnabled()
  })

  it('explains why six photos cannot be one item', async () => {
    await openBulkTab(['a', 'b', 'c', 'd', 'e', 'f'])
    tap('a', 'b', 'c', 'd', 'e', 'f')

    expect(screen.getByRole('button', { name: labels.merge })).toBeDisabled()
    expect(screen.getByText('An item can hold up to 5 photos.')).toBeInTheDocument()
  })

  it('shows the grouping the AI suggests, for the user to check', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ groups: [[1, 0], [2]] })))
    await openBulkTab(['back', 'front', 'other'])

    press(labels.suggest)

    await waitFor(() => expect(shown()).toEqual([['front', 'back'], ['other']]))
    expect(toast.success).toHaveBeenCalledWith('Sorted into 2 items. Check the groups before uploading.')
    expect(enqueueFiles).not.toHaveBeenCalled()
  })

  it('waits for the answer before it lets the photos be uploaded', async () => {
    let reply = (_: Response) => {}
    vi.mocked(fetch).mockReturnValue(new Promise<Response>((resolve) => (reply = resolve)))
    await openBulkTab(['a', 'b'])

    press(labels.suggest)

    await waitFor(() => expect(screen.getByRole('button', { name: 'Upload 2 Items' })).toBeDisabled())
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Single Item' }))
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Bulk Upload' }))
    expect(await screen.findByRole('button', { name: labels.suggesting })).toBeDisabled()
    reply(new Response(JSON.stringify({ groups: [[0, 1]] })))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Upload 1 Item' })).toBeEnabled())
  })

  it('keeps the keyboard focus on the photos after the toolbar goes away', async () => {
    await openBulkTab(['a', 'b', 'c'])
    const tile = (name: string) => screen.getByAltText(`${name}.jpg`).closest('button')
    tap('b', 'c')
    press(labels.merge)
    expect(tile('b')).toHaveFocus()
    tap('b')
    press(labels.remove)
    expect(tile('c')).toHaveFocus()
    tap('c')
    press(labels.remove)
    expect(tile('a')).toHaveFocus()
  })

  it('says so when the AI finds nothing to group', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ groups: [[0], [1]] })))
    await openBulkTab(['a', 'b'])

    press(labels.suggest)

    await waitFor(() => expect(toast.info).toHaveBeenCalledWith(labels.noneFound))
  })

  it('keeps the photos as they were when the AI fails', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ error_code: 'AI_UNREACHABLE' }), { status: 502 }))
    await openBulkTab(['a', 'b', 'c'])
    tap('a', 'b')
    press(labels.merge)

    press(labels.suggest)

    await waitFor(() => expect(screen.getByRole('button', { name: labels.suggest })).toBeEnabled())
    expect(shown()).toEqual([['a', 'b'], ['c']])
  })

  it('leaves only manual grouping when the AI is off', async () => {
    await openBulkTab(['a', 'b'], false)

    expect(screen.queryByRole('button', { name: labels.suggest })).not.toBeInTheDocument()
    tap('a', 'b')
    expect(screen.getByRole('button', { name: labels.merge })).toBeEnabled()
  })
})
