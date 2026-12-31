import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import { useState, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/lib/api'
import { GROUPING_BATCH_SIZE, useSuggestPhotoGroups } from '@/lib/hooks/use-photo-groups'
import type { PhotoGroups } from '@/lib/photo-groups'
import { shrinkPhoto } from '@/lib/shrink-photo'

const photo = (id: string) => ({ id, file: new File(['x'], `${id}.jpg`, { type: 'image/jpeg' }) })

function answer(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function renderSuggest(initial: PhotoGroups) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return renderHook(
    () => {
      const [groups, setGroups] = useState(initial)
      return { groups, setGroups, suggest: useSuggestPhotoGroups(groups, setGroups) }
    },
    { wrapper }
  ).result
}

const sentNames = (call: unknown[]) =>
  ((call[1] as RequestInit).body as FormData).getAll('images').map((f) => (f as File).name)

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn())
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('useSuggestPhotoGroups', () => {
  it('sorts the photos by the positions in the answer', async () => {
    vi.mocked(fetch).mockResolvedValue(answer({ groups: [[1, 0], [2]] }))
    const hook = renderSuggest([['a'], ['b'], ['c']])

    const result = await act(() => hook.current.suggest.mutateAsync(['a', 'b', 'c'].map(photo)))

    expect(hook.current.groups).toEqual([['b', 'a'], ['c']])
    expect(result).toEqual({ items: 2, changed: true })
    const [call] = vi.mocked(fetch).mock.calls
    expect(call[0]).toBe('/api/v1/items/suggest-groups')
    expect(sentNames(call)).toEqual(['a.jpg', 'b.jpg', 'c.jpg'])
  })

  it('reports that nothing changed when every photo stands alone', async () => {
    vi.mocked(fetch).mockResolvedValue(answer({ groups: [[0], [1]] }))
    const hook = renderSuggest([['a'], ['b']])

    const result = await act(() => hook.current.suggest.mutateAsync(['a', 'b'].map(photo)))

    expect(result).toEqual({ items: 2, changed: false })
  })

  it('asks in batches the server accepts and keeps the finished ones when a later one fails', async () => {
    const photos = Array.from({ length: GROUPING_BATCH_SIZE + 2 }, (_, i) => photo(`p${i}`))
    vi.mocked(fetch)
      .mockResolvedValueOnce(answer({ groups: [[0, 1]] }))
      .mockResolvedValueOnce(answer({ error_code: 'AI_UNREACHABLE' }, 502))
    const hook = renderSuggest(photos.map(({ id }) => [id]))

    await act(async () => {
      await expect(hook.current.suggest.mutateAsync(photos)).rejects.toMatchObject({ code: 'AI_UNREACHABLE' })
    })

    expect(vi.mocked(fetch).mock.calls.map((call) => sentNames(call).length)).toEqual([GROUPING_BATCH_SIZE, 2])
    expect(hook.current.groups[0]).toEqual(['p0', 'p1'])
    expect(hook.current.groups).toHaveLength(photos.length - 1)
  })

  it('stops asking once the photos are gone', async () => {
    const photos = Array.from({ length: GROUPING_BATCH_SIZE + 2 }, (_, i) => photo(`p${i}`))
    const hook = renderSuggest(photos.map(({ id }) => [id]))
    let reply = (_: Response) => {}
    vi.mocked(fetch).mockReturnValue(new Promise<Response>((resolve) => (reply = resolve)))
    let asked: Promise<unknown> = Promise.resolve()
    await act(async () => {
      asked = hook.current.suggest.mutateAsync(photos)
      await vi.waitFor(() => expect(fetch).toHaveBeenCalled())
    })

    act(() => hook.current.setGroups([]))
    await act(async () => {
      reply(answer({ groups: [[0, 1]] }))
      await asked
    })

    expect(fetch).toHaveBeenCalledTimes(1)
    expect(hook.current.groups).toEqual([])
  })

  it('rejects an answer it cannot read with an error the app reports', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response('<html>', { status: 200 }))
    const hook = renderSuggest([['a'], ['b']])

    await act(async () => {
      await expect(hook.current.suggest.mutateAsync(['a', 'b'].map(photo))).rejects.toBeInstanceOf(ApiError)
    })
  })
})

describe('shrinkPhoto', () => {
  const file = new File(['original'], 'IMG_1.HEIC', { type: 'image/heic' })

  function stubCanvas() {
    const canvas = { width: 0, height: 0, getContext: () => ({ drawImage: vi.fn() }), toBlob: (done: BlobCallback) => done(new Blob(['small'], { type: 'image/jpeg' })) }
    vi.spyOn(document, 'createElement').mockReturnValue(canvas as unknown as HTMLCanvasElement)
    return canvas
  }

  it('sends a small JPEG named as one, since the server decodes by extension', async () => {
    const close = vi.fn()
    vi.stubGlobal('createImageBitmap', vi.fn().mockResolvedValue({ width: 3000, height: 4000, close }))
    const canvas = stubCanvas()

    const small = await shrinkPhoto(file)

    expect([small.name, small.type]).toEqual(['photo.jpg', 'image/jpeg'])
    expect([canvas.width, canvas.height]).toEqual([600, 800])
    expect(close).toHaveBeenCalled()
  })

  it('never enlarges a photo', async () => {
    vi.stubGlobal('createImageBitmap', vi.fn().mockResolvedValue({ width: 300, height: 200, close: vi.fn() }))
    const canvas = stubCanvas()

    await shrinkPhoto(file)

    expect([canvas.width, canvas.height]).toEqual([300, 200])
  })

  it('falls back to the original when the browser cannot decode it', async () => {
    expect(await shrinkPhoto(file)).toBe(file)
    vi.stubGlobal('createImageBitmap', vi.fn().mockRejectedValue(new Error('unsupported')))
    expect(await shrinkPhoto(file)).toBe(file)
  })
})
