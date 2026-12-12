import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'
import { FeedbackDialog } from '@/components/feedback-dialog'
import { api, ApiError } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import { GRID_PAGE_SIZE } from '@/lib/pagination'

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('next-intl', () => ({
  useLocale: () => 'en',
  useTranslations: (namespace?: string) => {
    const t = (key: string) =>
      namespace === 'errors' && key === 'WORN_DATE_IN_FUTURE' ? "A wear can't be dated after today." : key
    t.has = (key: string) => namespace !== 'errors' || key === 'WORN_DATE_IN_FUTURE'
    return t
  },
}))

const item = (id: string) => ({
  id,
  name: `Item ${id}`,
  type: 'shirt',
  image_path: `/${id}.jpg`,
  is_archived: false,
})

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  vi.mocked(api.get).mockReset()
  vi.mocked(api.post).mockReset()
  vi.mocked(toast.error).mockReset()
})

describe('FeedbackDialog wore-instead picker', () => {
  it('shows the cached first page after the search debounce settles', async () => {
    vi.mocked(api.get).mockResolvedValue({
      items: [item('b')],
      total: 1,
      page: 1,
      page_size: GRID_PAGE_SIZE,
      has_more: false,
    })
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    })
    client.setQueryData(queryKeys.items.list({ is_archived: false }, 1, GRID_PAGE_SIZE), {
      items: [item('a')],
      total: 1,
      page: 1,
      page_size: GRID_PAGE_SIZE,
      has_more: false,
    })

    render(
      <QueryClientProvider client={client}>
        <FeedbackDialog outfit={{ id: 'o1', items: [], feedback: null }} open onClose={() => {}} />
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: /noWoreSomethingElse/ }))
    await act(() => vi.advanceTimersByTimeAsync(500))

    expect(screen.getByText('Item a')).toBeInTheDocument()
    expect(screen.queryByText('noItemsInWardrobe')).not.toBeInTheDocument()
  })

  it('shows the whole photo of each wardrobe tile instead of cropping it', async () => {
    vi.mocked(api.get).mockResolvedValue({
      items: [item('a')],
      total: 1,
      page: 1,
      page_size: GRID_PAGE_SIZE,
      has_more: false,
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <QueryClientProvider client={client}>
        <FeedbackDialog outfit={{ id: 'o1', items: [], feedback: null }} open onClose={() => {}} />
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: /noWoreSomethingElse/ }))
    await act(() => vi.advanceTimersByTimeAsync(500))

    const photo = screen.getByAltText('Item a')
    expect(photo).toHaveClass('object-contain')
    expect(photo).not.toHaveClass('object-cover')
  })
})

describe('FeedbackDialog submit errors', () => {
  const openWoreInstead = async () => {
    vi.mocked(api.get).mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: GRID_PAGE_SIZE,
      has_more: false,
    })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <FeedbackDialog outfit={{ id: 'o1', items: [], feedback: null }} open onClose={() => {}} />
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: /noWoreSomethingElse/ }))
    await act(() => vi.advanceTimersByTimeAsync(500))
  }

  it('shows the translated message for a coded error', async () => {
    vi.mocked(api.post).mockRejectedValue(
      new ApiError('A wear cannot be dated after today', 400, {
        detail: 'A wear cannot be dated after today',
        error_code: 'WORN_DATE_IN_FUTURE',
      }),
    )
    await openWoreInstead()

    fireEvent.click(screen.getByRole('button', { name: 'skip' }))
    await act(() => vi.advanceTimersByTimeAsync(0))

    expect(toast.error).toHaveBeenCalledWith("A wear can't be dated after today.")
  })

  it('falls back to the generic message for an uncoded error', async () => {
    vi.mocked(api.post).mockRejectedValue(new Error('boom'))
    await openWoreInstead()

    fireEvent.click(screen.getByRole('button', { name: 'skip' }))
    await act(() => vi.advanceTimersByTimeAsync(0))

    expect(toast.error).toHaveBeenCalledWith('submitError')
  })
})
