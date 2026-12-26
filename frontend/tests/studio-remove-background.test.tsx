import { QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { useEffect, useState, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const get = vi.hoisted(() => vi.fn())
const mutateAsync = vi.hoisted(() => vi.fn())
const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }))
const features = vi.hoisted(() => ({ background_removal: true }))

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get },
}))
vi.mock('sonner', () => ({ toast }))
vi.mock('@/lib/hooks/use-features', () => ({ useFeatures: () => ({ data: features }) }))
vi.mock('@/lib/hooks/use-items', () => ({ useRemoveBackground: () => ({ mutateAsync }) }))
vi.mock('@/lib/hooks/query-timing', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/query-timing')>()),
  processingPollInterval: () => 10,
}))
const invalidatePrimaryImageQueries = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/cache-invalidation', () => ({ invalidatePrimaryImageQueries }))
// The board stands in for Konva: it reports what became of each photo's background, as
// the real board does once the photos load.
vi.mock('next/dynamic', () => ({
  default: () =>
    function FakeBoard({ onCutout }: { onCutout?: (id: string, background: string) => void }) {
      useEffect(() => {
        onCutout?.('1', 'kept')
        onCutout?.('2', 'white')
        onCutout?.('3', 'coloured')
      }, [onCutout])
      return null
    },
}))

import { ApiError, NetworkError } from '@/lib/api'
import { CanvasPanel } from '@/components/studio/canvas-panel'
import { createQueryClient } from '@/lib/query-client'
import { studioReducer, INITIAL_STUDIO_STATE, type StudioItem } from '@/lib/studio/editor-state'
import { useBoardBackgroundRemoval } from '@/lib/studio/use-board-background-removal'

function studioItem(id: string, type: string): StudioItem {
  return { id, type, name: null, thumbnail_url: null, image_url: `/${id}.jpg` }
}

const sweatshirt = studioItem('1', 'sweatshirt')
const shirt = studioItem('2', 'shirt')
const pinkSweatshirt = studioItem('3', 'sweatshirt')

beforeEach(() => {
  vi.clearAllMocks()
  mutateAsync.mockResolvedValue({})
  features.background_removal = true
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private callback: ResizeObserverCallback) {}
      observe() {
        this.callback(
          [{ contentRect: { width: 400 } } as ResizeObserverEntry],
          this as unknown as ResizeObserver
        )
      }
      disconnect() {}
    }
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

// The chips under the board select a garment; each has aria-pressed, in board order.
function selectGarment(index: number) {
  fireEvent.click(screen.getAllByRole('button', { pressed: false })[index])
}

describe('CanvasPanel background removal', () => {
  it('offers it for a garment whose photo kept its background', () => {
    const onRemoveBackground = vi.fn()
    render(
      <CanvasPanel
        items={[sweatshirt, shirt]}
        onRemove={vi.fn()}
        onRemoveBackground={onRemoveBackground}
      />
    )

    selectGarment(0)
    fireEvent.click(screen.getByRole('button', { name: 'removeBackground' }))
    expect(onRemoveBackground).toHaveBeenCalledWith(sweatshirt)
  })

  it('offers it for a garment cut out from a background that is not white', () => {
    const onRemoveBackground = vi.fn()
    render(
      <CanvasPanel
        items={[shirt, pinkSweatshirt]}
        onRemove={vi.fn()}
        onRemoveBackground={onRemoveBackground}
      />
    )

    selectGarment(1)
    fireEvent.click(screen.getByRole('button', { name: 'removeBackground' }))
    expect(onRemoveBackground).toHaveBeenCalledWith(pinkSweatshirt)
  })

  it('does not offer it for a garment on white', () => {
    render(<CanvasPanel items={[sweatshirt, shirt]} onRemove={vi.fn()} onRemoveBackground={vi.fn()} />)

    selectGarment(1)
    expect(screen.queryByRole('button', { name: 'removeBackground' })).toBeNull()
  })

  it('does not offer it when the server cannot remove backgrounds', () => {
    render(<CanvasPanel items={[sweatshirt, shirt]} onRemove={vi.fn()} />)

    selectGarment(0)
    expect(screen.queryByRole('button', { name: 'removeBackground' })).toBeNull()
  })

  it('says the removal is running and does not start it twice', () => {
    render(
      <CanvasPanel
        items={[sweatshirt, shirt]}
        onRemove={vi.fn()}
        onRemoveBackground={vi.fn()}
        removingBackground={['1']}
      />
    )

    selectGarment(0)
    expect(screen.getByRole('button', { name: 'removeBackground' })).toBeDisabled()
    expect(screen.getByText('removingBackground')).toBeTruthy()
  })
})

describe('UPDATE_PHOTO', () => {
  it('swaps the photo of a garment without marking the outfit changed', () => {
    const state = { ...INITIAL_STUDIO_STATE, items: [sweatshirt, shirt] }
    const next = studioReducer(state, {
      type: 'UPDATE_PHOTO',
      item: { ...sweatshirt, image_url: '/1-clean.jpg', medium_url: '/1-clean-m.jpg' },
    })

    expect(next.items[0]).toMatchObject({ image_url: '/1-clean.jpg', medium_url: '/1-clean-m.jpg' })
    expect(next.items[1]).toBe(shirt)
    expect(next.isDirty).toBe(false)
  })
})

function wrapper({ children }: { children: ReactNode }) {
  const [client] = useState(() => createQueryClient(String))
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe('useBoardBackgroundRemoval', () => {
  it('hands the new photo to the board once the server is done', async () => {
    get
      .mockResolvedValueOnce({ ...sweatshirt, status: 'processing' })
      .mockResolvedValue({ ...sweatshirt, status: 'ready', image_url: '/1-clean.jpg' })
    const onPhoto = vi.fn()
    const { result } = renderHook(() => useBoardBackgroundRemoval(onPhoto), { wrapper })

    act(() => result.current.start?.(sweatshirt))
    expect(mutateAsync).toHaveBeenCalledWith({ id: '1' })
    expect(result.current.removing).toEqual(['1'])

    await waitFor(() => expect(onPhoto).toHaveBeenCalled())
    expect(onPhoto.mock.calls[0][0]).toMatchObject({ id: '1', image_url: '/1-clean.jpg' })
    expect(result.current.removing).toEqual([])
    // The wardrobe list shows the item again at once, with its new photo.
    expect(invalidatePrimaryImageQueries).toHaveBeenCalledWith(expect.anything(), '1')
  })

  it('waits while the server still shows the old photo, whatever its signature', async () => {
    get.mockResolvedValue({ ...sweatshirt, status: 'ready', image_url: '/1.jpg?sig=fresh' })
    const onPhoto = vi.fn()
    const { result } = renderHook(() => useBoardBackgroundRemoval(onPhoto), { wrapper })

    act(() => result.current.start?.(sweatshirt))
    await waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(2))
    expect(onPhoto).not.toHaveBeenCalled()
    expect(result.current.removing).toEqual(['1'])
  })

  it('takes the garment off the board when the removal fails', async () => {
    get
      .mockResolvedValueOnce({ ...sweatshirt, status: 'processing' })
      .mockResolvedValue({ ...sweatshirt, status: 'error' })
    const onPhoto = vi.fn()
    const onFailed = vi.fn()
    const { result } = renderHook(() => useBoardBackgroundRemoval(onPhoto, onFailed), { wrapper })

    act(() => result.current.start?.(sweatshirt))
    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(onFailed).toHaveBeenCalledWith('1')
    expect(onPhoto).not.toHaveBeenCalled()
    expect(result.current.removing).toEqual([])
  })

  it('does not wait for a removal that failed before it was seen running', async () => {
    get.mockResolvedValue({ ...sweatshirt, status: 'error' })
    const onFailed = vi.fn()
    const { result } = renderHook(() => useBoardBackgroundRemoval(vi.fn(), onFailed), { wrapper })

    act(() => result.current.start?.(sweatshirt))
    await waitFor(() => expect(result.current.removing).toEqual([]))
    expect(onFailed).toHaveBeenCalledWith('1')
  })

  it('stops waiting when the item can no longer be read', async () => {
    get.mockRejectedValue(new ApiError('Item not found', 404, null))
    const onPhoto = vi.fn()
    const { result } = renderHook(() => useBoardBackgroundRemoval(onPhoto), { wrapper })

    act(() => result.current.start?.(sweatshirt))
    await waitFor(() => expect(result.current.removing).toEqual([]))
    expect(toast.error).toHaveBeenCalled()
    expect(onPhoto).not.toHaveBeenCalled()
  })

  it('keeps waiting through a failed poll while the removal is still running', async () => {
    get
      .mockResolvedValueOnce({ ...sweatshirt, status: 'processing' })
      .mockRejectedValueOnce(new NetworkError('unreachable'))
      .mockRejectedValueOnce(new NetworkError('unreachable'))
      .mockResolvedValue({ ...sweatshirt, status: 'ready', image_url: '/1-clean.jpg' })
    const onPhoto = vi.fn()
    const { result } = renderHook(() => useBoardBackgroundRemoval(onPhoto), { wrapper })

    act(() => result.current.start?.(sweatshirt))
    await waitFor(() => expect(onPhoto).toHaveBeenCalled())
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('stops waiting for each removal the server refused, even when two were started together', async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve({ ...studioItem(url.split('/').pop()!, 'shirt'), status: 'ready' })
    )
    mutateAsync.mockRejectedValue(new Error('refused'))
    const { result } = renderHook(() => useBoardBackgroundRemoval(vi.fn()), { wrapper })

    act(() => {
      result.current.start?.(sweatshirt)
      result.current.start?.(shirt)
    })
    await waitFor(() => expect(result.current.removing).toEqual([]))
  })

  it('offers nothing when the server cannot remove backgrounds', () => {
    features.background_removal = false
    const { result } = renderHook(() => useBoardBackgroundRemoval(vi.fn()), { wrapper })
    expect(result.current.start).toBeNull()
  })
})
