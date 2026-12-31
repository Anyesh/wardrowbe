import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AddItemDialog } from '@/components/add-item-dialog'
import { queryKeys } from '@/lib/hooks/query-keys'

vi.unmock('next-intl')
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } }))

function catalog(namespace: string) {
  return JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
}
const labels = catalog('wardrobe').itemDetail

async function submitWithPrice(price: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(queryKeys.features, { background_removal: false, max_upload_size_mb: 20 })
  const messages = Object.fromEntries(['wardrobe', 'constants', 'common', 'errors'].map((ns) => [ns, catalog(ns)]))
  render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={messages} onError={() => {}}>
        <AddItemDialog open onOpenChange={() => {}} />
      </NextIntlClientProvider>
    </QueryClientProvider>
  )
  fireEvent.change(document.querySelector('input[type="file"]')!, {
    target: { files: [new File(['a'], 'a.jpg', { type: 'image/jpeg' })] },
  })
  fireEvent.change(await screen.findByLabelText(labels.purchasePrice), { target: { value: price } })
  fireEvent.click(screen.getByRole('button', { name: 'Add Item' }))
}

const createCalls = () => vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST')

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => 'blob:preview')
  URL.revokeObjectURL = vi.fn()
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 201 })))
  vi.mocked(toast.error).mockClear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('the price of a new item', () => {
  it('can be typed with a decimal comma', async () => {
    await submitWithPrice('12,50')
    await waitFor(() => expect(createCalls()).toHaveLength(1))
    expect((createCalls()[0][1]!.body as FormData).get('purchase_price')).toBe('12.50')
  })

  it('stops the upload when it cannot be read', async () => {
    await submitWithPrice('1.234,50')
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(labels.invalidPrice))
    expect(createCalls()).toHaveLength(0)
  })
})
