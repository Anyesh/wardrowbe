import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StrictMode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { SplitPhotoDialog } from '@/components/split-photo-dialog'
import { ApiError, NetworkError, api } from '@/lib/api'
import { createQueryClient } from '@/lib/query-client'
import { MAX_BOXES } from '@/lib/split-boxes'
import enErrors from '@/messages/en/errors.json'

vi.mock('@/lib/api', async () => ({
  ...(await vi.importActual('@/lib/api')),
  api: { get: vi.fn(), post: vi.fn() },
  setAccessToken: vi.fn(),
}))
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))
vi.mock('next-intl', async () => {
  const errors = (await import('@/messages/en/errors.json')).default as unknown as Record<string, string>
  return {
    useLocale: () => 'en',
    useTranslations: (namespace?: string) => {
      const t = (key: string) => (namespace === 'errors' ? (errors[key] ?? key) : key)
      t.has = (key: string) => namespace !== 'errors' || key in errors
      return t
    },
  }
})

const errors = enErrors as unknown as Record<string, string>

const garment = (left: number, top: number, type = 'shirt') => ({
  type,
  colors: [],
  left,
  top,
  width: 0.3,
  height: 0.3,
})

const coded = (status: number, error_code: string, message = 'Raw server text') =>
  new ApiError(message, status, { detail: message, error_code })

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

function renderDialog(props: Partial<React.ComponentProps<typeof SplitPhotoDialog>> = {}, strict = false) {
  const onClose = vi.fn()
  const onDone = vi.fn()
  // The app's client, so the global error toast is live and a second toast would show.
  const client = createQueryClient(() => 'error')
  const dialog = (
    <QueryClientProvider client={client}>
      <SplitPhotoDialog itemId="item-1" imageUrl="/p.jpg" open onClose={onClose} onDone={onDone} {...props} />
    </QueryClientProvider>
  )
  render(strict ? <StrictMode>{dialog}</StrictMode> : dialog)
  return { onClose, onDone }
}

beforeEach(() => {
  vi.mocked(api.post).mockReset()
  toast.success.mockReset()
  toast.error.mockReset()
  Element.prototype.setPointerCapture = vi.fn()
  Element.prototype.releasePointerCapture = vi.fn()
  Element.prototype.getBoundingClientRect = () =>
    ({ x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 600, width: 400, height: 600, toJSON: () => ({}) }) as DOMRect
})

describe('SplitPhotoDialog', () => {
  it.each([
    { name: 'plain', strict: false, drawn: 0, total: 2 },
    { name: 'strict mode', strict: true, drawn: 0, total: 2 },
    { name: 'a box drawn while detecting', strict: true, drawn: 1, total: 3 },
    { name: 'boxes drawn up to the limit while detecting', strict: true, drawn: MAX_BOXES - 1, total: MAX_BOXES },
  ])('asks the AI once and adds a numbered box per garment ($name)', async ({ strict, drawn, total }) => {
    const detection = deferred<{ garments: ReturnType<typeof garment>[] }>()
    vi.mocked(api.post).mockReturnValueOnce(detection.promise)

    renderDialog({}, strict)

    expect(await screen.findByText('detecting')).toBeInTheDocument()
    const add = screen.getByRole('button', { name: 'addBox' })
    if (drawn > 0) {
      expect(add).toBeEnabled()
      for (let i = 0; i < drawn; i++) fireEvent.click(add)
      expect(screen.getByTestId(`split-box-${drawn}`)).toBeInTheDocument()
    }

    detection.resolve({ garments: [garment(0.1, 0.1), garment(0.5, 0.5, 'jeans')] })

    expect(await screen.findByTestId(`split-box-${total}`)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('detecting')).not.toBeInTheDocument())
    expect(screen.queryByTestId(`split-box-${total + 1}`)).not.toBeInTheDocument()
    expect(parseFloat(screen.getByTestId(`split-box-${drawn + 1}`).style.left)).toBeCloseTo(7)
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(api.post).toHaveBeenCalledWith('/items/item-1/detect-garments')
    // Adding a second box by hand settles the first one as this item's photo.
    expect(screen.getByRole('button', { name: drawn > 1 ? 'updateAndCreate' : 'create' })).toBeEnabled()
    if (total === MAX_BOXES) expect(add).toBeDisabled()
  })

  it('positions each box as a percentage of the photo', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [garment(0.1, 0.2)] })

    renderDialog()

    const box = await screen.findByTestId('split-box-1')
    // The detected 30% box gets a tenth of its size as margin on each side.
    expect(parseFloat(box.style.left)).toBeCloseTo(7)
    expect(parseFloat(box.style.top)).toBeCloseTo(17)
    expect(parseFloat(box.style.width)).toBeCloseTo(36)
  })

  it('removes a box', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [garment(0.1, 0.1), garment(0.5, 0.5)] })
    renderDialog()
    await screen.findByTestId('split-box-2')

    // the test translator returns the key, so both remove buttons share a name: take the second
    fireEvent.click(screen.getAllByRole('button', { name: 'removeBox' })[1])

    await waitFor(() => expect(screen.queryByTestId('split-box-2')).not.toBeInTheDocument())
    expect(screen.getByTestId('split-box-1')).toBeInTheDocument()
  })

  it('adds a box by hand, up to the limit', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [] })
    renderDialog()
    expect(await screen.findByText('noneFound')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'create' })).toBeDisabled()

    const add = screen.getByRole('button', { name: 'addBox' })
    fireEvent.click(add)
    for (let i = 1; i < MAX_BOXES; i++) fireEvent.click(add)

    expect(screen.getByTestId(`split-box-${MAX_BOXES}`)).toBeInTheDocument()
    expect(add).toBeDisabled()
    // The first box was this item's photo and stays so as more are added.
    expect(screen.getByRole('button', { name: 'updateAndCreate' })).toBeEnabled()
    expect(screen.getAllByRole('checkbox')[0]).not.toBeChecked()
    expect(screen.getAllByRole('checkbox')[1]).toBeChecked()
  })

  it('moves a box when it is dragged', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [garment(0.1, 0.1)] })
    renderDialog()
    const box = await screen.findByTestId('split-box-1')

    fireEvent.pointerDown(box, { clientX: 100, clientY: 100, pointerId: 1 })
    fireEvent.pointerMove(box, { clientX: 140, clientY: 160, pointerId: 1 })
    fireEvent.pointerUp(box, { pointerId: 1 })

    // 40px of 400 across, 60px of 600 down: a tenth each way
    expect(parseFloat(box.style.left)).toBeCloseTo(17)
    expect(parseFloat(box.style.top)).toBeCloseTo(17)
    expect(parseFloat(box.style.width)).toBeCloseTo(36)
  })

  it('resizes a box from a corner without moving the opposite corner', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [garment(0.1, 0.1)] })
    renderDialog()
    const box = await screen.findByTestId('split-box-1')
    const handle = box.querySelector('[data-handle="se"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientX: 160, clientY: 240, pointerId: 1 })
    fireEvent.pointerMove(handle, { clientX: 200, clientY: 300, pointerId: 1 })
    fireEvent.pointerUp(handle, { pointerId: 1 })

    expect(parseFloat(box.style.left)).toBeCloseTo(7)
    expect(parseFloat(box.style.top)).toBeCloseTo(7)
    expect(parseFloat(box.style.width)).toBeCloseTo(46)
    expect(parseFloat(box.style.height)).toBeCloseTo(46)
  })

  it('creates the items from the boxes as they are now, then closes', async () => {
    vi.mocked(api.post)
      .mockResolvedValueOnce({ garments: [garment(0.1, 0.1), garment(0.5, 0.5)] })
      .mockResolvedValueOnce({ source_id: 'item-1', item_ids: ['a', 'b'] })
    const { onClose, onDone } = renderDialog()
    await screen.findByTestId('split-box-2')

    fireEvent.click(screen.getByRole('button', { name: 'create' }))

    await waitFor(() => expect(onDone).toHaveBeenCalled())
    expect(onClose).toHaveBeenCalled()
    expect(api.post).toHaveBeenLastCalledWith('/items/item-1/split', {
      boxes: [
        { left: 0.07, top: 0.07, width: 0.36, height: 0.36, create_new: true },
        { left: 0.47, top: 0.47, width: 0.36, height: 0.36, create_new: true },
      ],
    })
    expect(toast.success).toHaveBeenCalled()
  })

  it('only updates the photo of a single box, and leaves the item open', async () => {
    vi.mocked(api.post)
      .mockResolvedValueOnce({ garments: [garment(0.1, 0.1)] })
      .mockResolvedValueOnce({ source_id: 'item-1', item_ids: [] })
    const { onClose, onDone } = renderDialog()
    await screen.findByTestId('split-box-1')
    expect(screen.getByRole('checkbox')).not.toBeChecked()
    expect(screen.getByText('keepNote')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'updatePhoto' }))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(onDone).not.toHaveBeenCalled()
    expect(api.post).toHaveBeenLastCalledWith('/items/item-1/split', {
      boxes: [{ left: 0.07, top: 0.07, width: 0.36, height: 0.36, create_new: false }],
    })
    expect(toast.success).toHaveBeenCalledWith('photoUpdated')
  })

  it('makes a new item from a single box when its checkbox is ticked', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [garment(0.1, 0.1)] })
    renderDialog()
    await screen.findByTestId('split-box-1')

    fireEvent.click(screen.getByRole('checkbox'))

    expect(screen.getByRole('checkbox')).toBeChecked()
    expect(screen.getByRole('button', { name: 'create' })).toBeEnabled()
    expect(screen.getByText('archiveNote')).toBeInTheDocument()
  })

  it('lets only one box be the photo of the item', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ garments: [garment(0.1, 0.1), garment(0.5, 0.5)] })
    renderDialog()
    await screen.findByTestId('split-box-2')
    const [first, second] = screen.getAllByRole('checkbox')
    expect(first).toBeChecked()
    expect(second).toBeChecked()

    fireEvent.click(first)
    fireEvent.click(second)

    expect(first).toBeChecked()
    expect(second).not.toBeChecked()
    expect(screen.getByRole('button', { name: 'updateAndCreate' })).toBeEnabled()
  })

  it.each([
    { name: 'an archived source', error: coded(409, 'SOURCE_ARCHIVED'), text: errors.SOURCE_ARCHIVED },
    { name: 'a source with a job running', error: coded(409, 'SOURCE_BUSY'), text: errors.SOURCE_BUSY },
    { name: 'a missing photo', error: coded(404, 'IMAGE_NOT_FOUND'), text: errors.IMAGE_NOT_FOUND },
    { name: 'an uncoded 404', error: new ApiError('Item not found', 404, { detail: 'Item not found' }), text: 'createFailed' },
    { name: 'no connection', error: new NetworkError('unreachable'), text: errors.NETWORK_CONNECT_FAILED },
    { name: 'an unexpected error', error: new Error('boom'), text: 'createFailed' },
    { name: 'a signed-out session', error: new ApiError('Not authenticated', 401, {}), text: null },
  ])('keeps the dialog open and shows one translated toast when creating fails ($name)', async ({ error, text }) => {
    vi.mocked(api.post)
      .mockResolvedValueOnce({ garments: [garment(0.1, 0.1)] })
      .mockRejectedValueOnce(error)
    const { onClose, onDone } = renderDialog()
    await screen.findByTestId('split-box-1')

    fireEvent.click(screen.getByRole('button', { name: 'updatePhoto' }))

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByRole('button', { name: 'updatePhoto' })).toBeEnabled())
    if (text) {
      expect(toast.error).toHaveBeenCalledTimes(1)
      expect(toast.error).toHaveBeenCalledWith(text)
    } else {
      expect(toast.error).not.toHaveBeenCalled()
    }
    expect(onClose).not.toHaveBeenCalled()
    expect(onDone).not.toHaveBeenCalled()
    expect(screen.getByTestId('split-box-1')).toBeInTheDocument()
  })

  it.each([
    { name: 'vision switched off', error: coded(503, 'AI_VISION_DISABLED'), text: 'errors.visionDisabled', retry: false },
    { name: 'an unreachable AI', error: coded(502, 'AI_UNREACHABLE'), text: 'errors.aiUnreachable', retry: true },
    { name: 'a missing photo', error: coded(404, 'IMAGE_NOT_FOUND'), text: errors.IMAGE_NOT_FOUND, retry: true },
    { name: 'the rate limit', error: new ApiError('Too many requests', 429, { detail: 'Too many requests' }), text: 'errors.rateLimited', retry: true },
    { name: 'an uncoded server error', error: new ApiError('Internal Server Error', 500, {}), text: 'detectFailed', retry: true },
  ])('shows a detection failure inline, without a toast ($name)', async ({ error, text, retry }) => {
    vi.mocked(api.post).mockRejectedValueOnce(error)
    renderDialog()

    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(toast.error).not.toHaveBeenCalled()
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('Raw server text')).not.toBeInTheDocument()
    if (retry) expect(screen.getByRole('button', { name: 'retry' })).toBeInTheDocument()
    else expect(screen.queryByRole('button', { name: 'retry' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'addBox' })).toBeEnabled()
  })

  it('offers a retry when the AI cannot be reached, and keeps boxes drawn by hand', async () => {
    const retry = deferred<{ garments: ReturnType<typeof garment>[] }>()
    vi.mocked(api.post).mockRejectedValueOnce(new Error('503')).mockReturnValueOnce(retry.promise)
    renderDialog()

    expect(await screen.findByText('detectFailed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'addBox' }))
    expect(screen.getByTestId('split-box-1')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'retry' }))

    expect(await screen.findByText('detecting')).toBeInTheDocument()
    expect(screen.queryByText('detectFailed')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'retry' })).not.toBeInTheDocument()
    expect(api.post).toHaveBeenCalledTimes(2)

    retry.resolve({ garments: [garment(0.5, 0.5)] })

    expect(await screen.findByTestId('split-box-2')).toBeInTheDocument()
    expect(screen.getByTestId('split-box-1').style.left).toBe('30%')
    expect(parseFloat(screen.getByTestId('split-box-2').style.left)).toBeCloseTo(47)
  })
})
