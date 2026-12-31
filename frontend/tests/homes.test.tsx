import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HomeSwitcher } from '@/components/homes/home-switcher'
import { HomesCard } from '@/components/homes/homes-card'
import { MoveItemsDialog } from '@/components/homes/move-items-dialog'
import { api } from '@/lib/api'
import { hasSeveralPlaces, type Home } from '@/lib/hooks/use-homes'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('@/components/ui/dropdown-menu', async () => await import('./dropdown-mock'))

function home(id: string, over: Partial<Home> = {}): Home {
  return {
    id,
    name: id,
    timezone: 'UTC',
    location_lat: '1.5',
    location_lon: '2.5',
    location_name: 'Sampleville',
    is_current: false,
    item_count: 0,
    closets: [],
    ...over,
  }
}

const first = home('first', { name: null, is_current: true })
const second = home('Lake', { closets: [{ id: 'c1', name: 'Attic', item_count: 2 }] })

function show(ui: ReactElement, homes: Home[]) {
  vi.mocked(api.get).mockImplementation(async (path) =>
    path === '/homes' ? homes : { timezone: 'UTC' }
  )
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  client.setQueryData(['homes'], homes)
  client.setQueryData(['user-profile'], { timezone: 'UTC' })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('the current-home selector', () => {
  it('is not shown to someone with one home', () => {
    const { container } = show(<HomeSwitcher />, [first])
    expect(container).toBeEmptyDOMElement()
  })

  it('selects another home, and leaves the current one alone', async () => {
    vi.mocked(api.post).mockResolvedValue([first, second])
    show(<HomeSwitcher />, [first, second])

    const options = screen.getAllByRole('menuitem')
    expect(options.map((option) => option.textContent)).toEqual(['defaultName', 'Lake'])
    fireEvent.click(options[0])
    expect(api.post).not.toHaveBeenCalled()
    fireEvent.click(options[1])
    await waitFor(() => expect(vi.mocked(api.post).mock.calls[0][0]).toBe('/homes/Lake/select'))
  })
})

describe('homes in settings', () => {
  it('offers no choice of current home and no delete while there is one', () => {
    show(<HomesCard />, [first])
    expect(screen.getByText('defaultName')).toBeInTheDocument()
    expect(screen.queryByText('current')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'delete' })).not.toBeInTheDocument()
  })

  it('drops the old coordinates when the city changes, and keeps the unnamed home unnamed', async () => {
    vi.mocked(api.patch).mockResolvedValue([first])
    show(<HomesCard />, [first])

    fireEvent.click(screen.getByRole('button', { name: 'edit' }))
    fireEvent.change(screen.getByLabelText('city'), { target: { value: 'Otherton' } })
    fireEvent.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/homes/first', {
        timezone: 'UTC',
        location_name: 'Otherton',
        location_lat: null,
        location_lon: null,
      })
    )
  })

  it('leaves the location out of an edit that did not touch it', async () => {
    vi.mocked(api.patch).mockResolvedValue([first])
    show(<HomesCard />, [first])

    fireEvent.click(screen.getByRole('button', { name: 'edit' }))
    fireEvent.change(screen.getByLabelText('name'), { target: { value: 'Flat' } })
    fireEvent.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/homes/first', { timezone: 'UTC', name: 'Flat' })
    )
  })

  it('moves the items of a deleted home to the one that is left', async () => {
    vi.mocked(api.delete).mockResolvedValue([first])
    show(<HomesCard />, [first, second])

    const row = screen.getByText('Lake').closest('li')!
    fireEvent.click(within(row).getAllByRole('button', { name: 'delete' })[0])
    const dialog = screen.getByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'delete' }))

    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/homes/Lake?move_items_to=first')
    )
  })
})

describe('moving items', () => {
  it('starts from where the item is and sends both the home and the closet', async () => {
    vi.mocked(api.post).mockResolvedValue({ moved: 1, failed: 0, errors: [], has_more: false })
    const onMoved = vi.fn()
    show(
      <MoveItemsDialog
        open
        onOpenChange={vi.fn()}
        selection={{ item_ids: ['i1'] }}
        count={1}
        from={{ homeId: 'Lake', closetId: 'c1' }}
        onMoved={onMoved}
      />,
      [first, second]
    )

    fireEvent.click(screen.getByRole('button', { name: 'move' }))
    await waitFor(() => expect(onMoved).toHaveBeenCalled())
    const [path, body] = vi.mocked(api.post).mock.calls[0]
    expect(path).toBe('/items/bulk/move')
    expect(body).toMatchObject({ item_ids: ['i1'], home_id: 'Lake', closet_id: 'c1' })
  })
})

it('counts a closet as a second place', () => {
  expect(hasSeveralPlaces(undefined)).toBe(false)
  expect(hasSeveralPlaces([first])).toBe(false)
  expect(hasSeveralPlaces([second])).toBe(true)
  expect(hasSeveralPlaces([first, home('b')])).toBe(true)
})
