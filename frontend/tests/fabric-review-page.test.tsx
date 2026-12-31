import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'
import FabricReviewPage from '@/app/dashboard/wardrobe/fabrics/page'

const mutateAsync = vi.fn()
let items: unknown[] = []
let query: Record<string, unknown> = {}
let aiUiEnabled = true
const refetch = vi.fn()
const useItems = vi.fn((..._args: unknown[]) => ({
  data: { items, total: items.length },
  isLoading: false,
  isFetching: false,
  isError: false,
  refetch,
  ...query,
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }))
vi.mock('@/lib/hooks/use-features', () => ({ useAiUiEnabled: () => aiUiEnabled }))
vi.mock('@/lib/hooks/use-items', () => ({
  useItems: (...args: unknown[]) => useItems(...args),
  useUpdateItem: () => ({ mutateAsync }),
}))

const item = (id: string, type: string, tags = {}) => ({
  id,
  type,
  name: `Item ${id}`,
  tags: { colors: [], style: [], season: [], ...tags },
})

describe('fabric review page', () => {
  beforeAll(() => {
    // Radix Select calls these on open; jsdom does not implement them.
    Element.prototype.scrollIntoView = vi.fn()
    Element.prototype.hasPointerCapture = vi.fn(() => false)
    Element.prototype.releasePointerCapture = vi.fn()
  })

  beforeEach(() => {
    mutateAsync.mockReset().mockResolvedValue(undefined)
    vi.mocked(toast.error).mockClear()
    query = {}
    aiUiEnabled = true
    useItems.mockClear()
  })

  it('asks only for items whose fabric nobody has checked', () => {
    items = []
    render(<FabricReviewPage />)
    expect(useItems.mock.calls[0][0]).toMatchObject({ fabric_confirmed: false, status: 'ready' })
  })

  it('confirms the values as they stand, so agreeing with the AI is recorded too', async () => {
    items = [item('1', 'shirt', { material: 'corduroy', weight: 'heavy', sleeve: 'long' })]
    render(<FabricReviewPage />)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /confirm/ }))
    })
    expect(mutateAsync.mock.calls[0][0]).toEqual({
      id: '1',
      data: {
        tags: { material: 'corduroy', weight: 'heavy', sleeve: 'long', fabric_confirmed: true },
      },
    })
  })

  it('does not ask for sleeves on trousers', async () => {
    items = [item('2', 'pants', { weight: 'light' })]
    render(<FabricReviewPage />)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /confirm/ }))
    })
    expect(mutateAsync.mock.calls[0][0].data.tags).toEqual({
      material: null,
      weight: 'light',
      fabric_confirmed: true,
    })
  })

  it('drops an item from the list as soon as it is confirmed', () => {
    items = [item('3', 'pants', { fabric_confirmed: true }), item('4', 'pants')]
    render(<FabricReviewPage />)
    expect(screen.queryByText('Item 3')).toBeNull()
    expect(screen.getByText('Item 4')).toBeInTheDocument()
  })

  const pick = async (option: string) => {
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Enter' })
    fireEvent.click(screen.getByRole('option', { name: new RegExp(`${option}$`) }))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /confirm/ }))
    })
    return mutateAsync.mock.calls[0][0].data.tags
  }

  it('keeps the weight of a knit when its fiber is named', async () => {
    items = [item('5', 'polo', { material: 'knit', weight: 'light' })]
    render(<FabricReviewPage />)
    expect(await pick('cashmere')).toMatchObject({ material: 'cashmere', weight: 'light' })
  })

  it('sets the usual weight when any other fabric is corrected', async () => {
    items = [item('6', 'pants', { material: 'cotton', weight: 'medium' })]
    render(<FabricReviewPage />)
    expect(await pick('corduroy')).toMatchObject({ material: 'corduroy', weight: 'heavy' })
  })

  it('keeps the correction on screen and says so when saving fails', async () => {
    let fail = (_error: Error) => {}
    mutateAsync.mockImplementation(() => new Promise((_resolve, reject) => (fail = reject)))
    items = [item('7', 'pants', { material: 'cotton', weight: 'medium' })]
    const { rerender } = render(<FabricReviewPage />)
    await pick('corduroy')

    // The cached list already counts the item as confirmed while the request is under way.
    items = [item('7', 'pants', { material: 'corduroy', fabric_confirmed: true })]
    rerender(<FabricReviewPage />)
    expect(screen.getByRole('button', { name: /confirm/ })).toBeDisabled()

    items = [item('7', 'pants', { material: 'cotton', weight: 'medium' })]
    await act(async () => fail(new Error('offline')))
    expect(toast.error).toHaveBeenCalledWith('saveFailed')
    expect(screen.getByRole('combobox')).toHaveTextContent('corduroy')
    expect(screen.getByRole('button', { name: /confirm/ })).toBeEnabled()
  })

  it('does not call the fabrics checked when the list failed to load', () => {
    items = []
    query = { data: undefined, isError: true }
    render(<FabricReviewPage />)
    expect(screen.queryByText('done')).toBeNull()
    expect(screen.getByText('loadFailed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'retry' }))
    expect(refetch).toHaveBeenCalled()
  })

  it('says only that one type is done when a type is chosen', () => {
    items = []
    render(<FabricReviewPage />)
    expect(screen.getByText('done')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'shirt' }))
    expect(screen.queryByText('done')).toBeNull()
    expect(screen.getByText('doneForType')).toBeInTheDocument()
  })

  it('does not call the fabrics checked while the next items are loading', () => {
    items = [item('8', 'pants', { fabric_confirmed: true })]
    query = { isFetching: true }
    render(<FabricReviewPage />)
    expect(screen.queryByText('done')).toBeNull()
  })

  it('does not mention the AI when it is turned off', () => {
    aiUiEnabled = false
    render(<FabricReviewPage />)
    expect(screen.queryByText('description')).toBeNull()
    expect(screen.getByText('descriptionManual')).toBeInTheDocument()
  })

  it('explains a knit only here', () => {
    items = [item('9', 'sweater', { material: 'knit' })]
    render(<FabricReviewPage />)
    expect(screen.getByRole('combobox')).toHaveTextContent('knitFiberUnknown')
  })
})
