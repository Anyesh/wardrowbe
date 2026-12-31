import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ItemLookupDialog } from '@/components/item-lookup-dialog'
import { api } from '@/lib/api'
import type { Item } from '@/lib/types'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))

const candidate = {
  title: 'Acme Oxford Shirt',
  url: 'https://shop.example/p/1',
  site: 'shop.example',
  image_url: 'https://cdn.example/1.jpg',
  thumbnail_url: 'https://cdn.example/1-small.jpg',
}
const details = {
  page_read: true,
  name: 'Oxford Shirt',
  brand: 'Acme',
  color: 'navy',
  material: 'cotton',
  price: '49.95',
  currency: 'EUR',
  description: 'A shirt.',
  image_urls: ['https://cdn.example/2.jpg'],
}

let answers: Record<string, unknown>

function show(item: Partial<Item> = {}) {
  const onClose = vi.fn()
  const full = {
    id: 'i1',
    type: 'shirt',
    tags: { colors: [], style: [], season: [] },
    thumbnail_url: 'https://app.example/mine.jpg',
    ...item,
  } as unknown as Item
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ItemLookupDialog item={full} onClose={onClose} />
    </QueryClientProvider>
  )
  return onClose
}

const sent = (path: string) =>
  vi.mocked(api.post).mock.calls.filter(([p]) => p === `/items/i1/lookup${path}`).map(([, b]) => b)

beforeEach(() => {
  vi.clearAllMocks()
  answers = { '': { query: 'oxford', candidates: [candidate] }, '/details': details, '/apply': {} }
  vi.mocked(api.post).mockImplementation(async (path) => {
    const answer = answers[path.replace('/items/i1/lookup', '')]
    if (answer instanceof Error) throw answer
    return answer
  })
})

describe('finding an item online', () => {
  it('searches with the words of the item first, then with what the person types', async () => {
    show()
    await screen.findByText('Acme Oxford Shirt')
    expect(sent('')).toEqual([{ query: null }])

    const box = screen.getByLabelText('searchLabel')
    expect(box).toHaveValue('oxford')
    fireEvent.change(box, { target: { value: 'linen shirt' } })
    fireEvent.click(screen.getByRole('button', { name: 'search' }))
    await waitFor(() => expect(sent('')[1]).toEqual({ query: 'linen shirt' }))
  })

  it('does not tell the other site where its picture is shown', async () => {
    show()
    await screen.findByText('Acme Oxford Shirt')
    const picture = document.querySelector('img')!
    expect(picture).toHaveAttribute('src', candidate.thumbnail_url)
    expect(picture).toHaveAttribute('referrerpolicy', 'no-referrer')
  })

  it('fills in what the item lacks and saves only after the review', async () => {
    const onClose = show({ name: 'My shirt' })
    fireEvent.click(await screen.findByText('Acme Oxford Shirt'))

    expect(await screen.findByLabelText('name')).toHaveValue('My shirt')
    expect(screen.getByLabelText('brand')).toHaveValue('Acme')
    // What the shop asks is shown, not taken for what was paid.
    expect(screen.getByLabelText('purchasePrice')).toHaveValue('')
    expect(screen.getByText('shopPrice')).toBeInTheDocument()
    expect(screen.getByLabelText('notes')).toHaveValue('')
    expect(sent('/apply')).toEqual([])

    fireEvent.click(screen.getByRole('button', { name: 'save' }))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(sent('/apply')).toEqual([
      {
        image_url: candidate.image_url,
        item: {
          brand: 'Acme',
          primary_color: 'navy',
          tags: { material: 'cotton', source_url: candidate.url },
        },
      },
    ])
  })

  it('takes over a found value on request, and can keep the old photo and drop the link', async () => {
    show({ name: 'My shirt', brand: 'Acme', primary_color: 'navy' })
    fireEvent.click(await screen.findByText('Acme Oxford Shirt'))
    await screen.findByLabelText('name')

    fireEvent.click(screen.getAllByRole('button', { name: 'useFound' })[0])
    expect(screen.getByLabelText('name')).toHaveValue('Oxford Shirt')
    fireEvent.click(screen.getByRole('button', { name: 'keepMine' }))
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: 'save' }))
    await waitFor(() => expect(sent('/apply')).toHaveLength(1))
    expect(sent('/apply')[0]).toEqual({
      image_url: null,
      item: { name: 'Oxford Shirt', tags: { material: 'cotton' } },
    })
  })

  it('still offers the search result when the page cannot be read', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    answers['/details'] = new Error('no')
    show()
    fireEvent.click(await screen.findByText('Acme Oxford Shirt'))
    expect(await screen.findByText('pageNotRead')).toBeInTheDocument()
    expect(screen.getByLabelText('name')).toHaveValue('Acme Oxford Shirt')
  })

  it('asks for words when the item has none', async () => {
    answers[''] = { query: '', candidates: [] }
    show()
    expect(await screen.findByText('nothingToSearch')).toBeInTheDocument()
  })
})
