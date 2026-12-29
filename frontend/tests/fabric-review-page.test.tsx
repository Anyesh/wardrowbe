import { fireEvent, render, screen } from '@testing-library/react'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import FabricReviewPage from '@/app/dashboard/wardrobe/fabrics/page'

const mutate = vi.fn()
let items: unknown[] = []
const useItems = vi.fn((..._args: unknown[]) => ({
  data: { items, total: items.length },
  isLoading: false,
}))
vi.mock('@/lib/hooks/use-items', () => ({
  useItems: (...args: unknown[]) => useItems(...args),
  useUpdateItem: () => ({ mutate, isPending: false }),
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
    mutate.mockClear()
    useItems.mockClear()
  })

  it('asks only for items whose fabric nobody has checked', () => {
    items = []
    render(<FabricReviewPage />)
    expect(useItems.mock.calls[0][0]).toMatchObject({ fabric_confirmed: false, status: 'ready' })
  })

  it('confirms the values as they stand, so agreeing with the AI is recorded too', () => {
    items = [item('1', 'shirt', { material: 'corduroy', weight: 'heavy', sleeve: 'long' })]
    render(<FabricReviewPage />)
    fireEvent.click(screen.getByRole('button', { name: /confirm/ }))
    expect(mutate.mock.calls[0][0]).toEqual({
      id: '1',
      data: {
        tags: { material: 'corduroy', weight: 'heavy', sleeve: 'long', fabric_confirmed: true },
      },
    })
  })

  it('does not ask for sleeves on trousers', () => {
    items = [item('2', 'pants', { weight: 'light' })]
    render(<FabricReviewPage />)
    fireEvent.click(screen.getByRole('button', { name: /confirm/ }))
    expect(mutate.mock.calls[0][0].data.tags).toEqual({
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

  const pick = (option: string) => {
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Enter' })
    fireEvent.click(screen.getByRole('option', { name: new RegExp(`${option}$`) }))
    fireEvent.click(screen.getByRole('button', { name: /confirm/ }))
    return mutate.mock.calls[0][0].data.tags
  }

  it('keeps the weight of a knit when its fiber is named', () => {
    items = [item('5', 'polo', { material: 'knit', weight: 'light' })]
    render(<FabricReviewPage />)
    expect(pick('cashmere')).toMatchObject({ material: 'cashmere', weight: 'light' })
  })

  it('sets the usual weight when any other fabric is corrected', () => {
    items = [item('6', 'pants', { material: 'cotton', weight: 'medium' })]
    render(<FabricReviewPage />)
    expect(pick('corduroy')).toMatchObject({ material: 'corduroy', weight: 'heavy' })
  })
})
