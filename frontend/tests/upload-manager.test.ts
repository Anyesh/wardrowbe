// @vitest-environment node
import 'fake-indexeddb/auto'
import { IDBFactory } from 'fake-indexeddb'
import { QueryClient } from '@tanstack/react-query'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { enqueueFiles, getPendingUploads, markRetryable, markUploading } from '@/lib/upload-queue'
import * as manager from '@/lib/upload-manager'
import { queryKeys } from '@/lib/hooks/query-keys'

// This file runs in the node environment (not jsdom, see the directive
// above) - jsdom's FormData rejects a Blob that round-tripped through
// fake-indexeddb's structured-clone and came back as a different Blob
// implementation. Node's own File/Blob/FormData/fetch don't have that
// cross-realm identity problem, and the manager's logic under test has no
// DOM dependency anyway.
function makeFile(name: string): File {
  return new File(['x'], name, { type: 'image/jpeg' })
}

function makeSizedFile(name: string, sizeBytes: number): File {
  return new File([new Uint8Array(sizeBytes)], name, { type: 'image/jpeg' })
}

function jsonResponse(body: unknown, ok = true, status = 200) {
  return {
    ok,
    status,
    json: async () => body,
  } as Response
}

// Seeding the features query keeps the manager from spending a mocked fetch
// response on GET /health/features; without max_bulk_upload_count the
// manager falls back to learning the limit from the server's 400.
function clientWithFeatures(features: Record<string, unknown> = { background_removal: false }) {
  const client = new QueryClient()
  client.setQueryData(queryKeys.features, features)
  return client
}

beforeEach(() => {
  globalThis.indexedDB = new IDBFactory()
  vi.restoreAllMocks()
  vi.spyOn(globalThis, 'fetch')
  manager.init(clientWithFeatures())
})

describe('startDrain', () => {
  it('uploads staged records and removes them from the queue on success', async () => {
    await enqueueFiles([makeFile('a.jpg')], false)
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 1,
        failed: 0,
        results: [{ filename: 'a.jpg', success: true }],
      })
    )

    await manager.startDrain()

    expect(await getPendingUploads()).toHaveLength(0)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('treats a duplicate result as done, not a failure', async () => {
    await enqueueFiles([makeFile('a.jpg')], false)
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 1,
        failed: 0,
        results: [
          { filename: 'a.jpg', success: true, duplicate: true, existing_item_id: 'x' },
        ],
      })
    )

    await manager.startDrain()

    expect(await getPendingUploads()).toHaveLength(0)
  })

  it('marks a per-file validation failure terminal, visible in state', async () => {
    await enqueueFiles([makeFile('bad.jpg')], false)
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 0,
        failed: 1,
        results: [{ filename: 'bad.jpg', success: false, error: 'Invalid image format' }],
      })
    )

    await manager.startDrain()

    const state = await manager.getState()
    expect(state.terminalRecords).toHaveLength(1)
    expect(state.terminalRecords[0].lastError).toBe('Invalid image format')
  })

  it('fails only the oversize file in a chunk, without retrying the rest', async () => {
    await enqueueFiles([makeFile('a.jpg'), makeFile('big.jpg'), makeFile('c.jpg')], false)
    vi.mocked(fetch).mockReset()
    vi.mocked(fetch).mockImplementationOnce(async (_url, init) => {
      const names = (init?.body as FormData).getAll('images').map((f) => (f as File).name)
      const results = names.map((filename) =>
        filename === 'big.jpg'
          ? { filename, success: false, error: 'File exceeds the 50 MB upload limit' }
          : { filename, success: true }
      )
      return jsonResponse({ total: 3, successful: 2, failed: 1, results })
    })

    await manager.startDrain()

    const state = await manager.getState()
    expect(state.remaining).toBe(0)
    expect(state.terminalRecords).toEqual([
      expect.objectContaining({
        filename: 'big.jpg',
        lastError: 'File exceeds the 50 MB upload limit',
      }),
    ])
    const pending = await getPendingUploads()
    expect(pending.map((r) => r.filename)).toEqual(['big.jpg'])
    expect(pending[0].attempts).toBe(0)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('retries a whole-chunk network failure and eventually gives up as terminal', async () => {
    const dateSpy = vi.spyOn(Date, 'now')
    try {
      let now = Date.now()
      dateSpy.mockImplementation(() => now)

      await enqueueFiles([makeFile('a.jpg')], false)
      vi.mocked(fetch).mockRejectedValue(new Error('network down'))

      await manager.startDrain()
      let state = await manager.getState()
      expect(state.terminalRecords).toHaveLength(0)
      expect(state.remaining).toBe(1)

      // Each retry is gated by a backoff on updatedAt - advance the clock
      // past it before each subsequent drain pass, simulating separate
      // app-open sessions rather than a tight in-process loop.
      for (let i = 0; i < 5; i++) {
        now += 10 * 60 * 1000
        await manager.startDrain()
      }

      state = await manager.getState()
      expect(state.terminalRecords).toHaveLength(1)
    } finally {
      dateSpy.mockRestore()
    }
  })

  it('splits and retries within the server limit instead of failing the whole chunk', async () => {
    await enqueueFiles(
      [makeFile('a.jpg'), makeFile('b.jpg'), makeFile('c.jpg'), makeFile('d.jpg')],
      false
    )

    // setup.ts assigns global.fetch = vi.fn() once per file; the per-test
    // vi.spyOn in this file's beforeEach layers on top of that same mock, so
    // its call history isn't fully reset between tests without an explicit
    // mockReset() here.
    vi.mocked(fetch).mockReset()
    let n = 0
    vi.mocked(fetch).mockImplementation(async () => {
      n += 1
      if (n === 1) return jsonResponse(
          {
            detail: 'Maximum 2 images per bulk upload',
            error_code: 'BULK_LIMIT_EXCEEDED',
            params: { limit: 2 },
          },
          false,
          400
        )
      if (n === 2)
        return jsonResponse({
          total: 2,
          successful: 2,
          failed: 0,
          results: [
            { filename: 'a.jpg', success: true },
            { filename: 'b.jpg', success: true },
          ],
        })
      if (n === 3)
        return jsonResponse({
          total: 2,
          successful: 2,
          failed: 0,
          results: [
            { filename: 'c.jpg', success: true },
            { filename: 'd.jpg', success: true },
          ],
        })
      throw new Error(`unexpected extra fetch call #${n}`)
    })

    await manager.startDrain()

    expect(await getPendingUploads()).toHaveLength(0)
    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it('reads every file into memory before rewriting its record, and sends those bytes', async () => {
    await enqueueFiles(
      [
        new File(['abcd'], 'a.jpg', { type: 'image/jpeg' }),
        new File(['efgh'], 'b.jpg', { type: 'image/jpeg' }),
      ],
      false
    )
    const read = vi.spyOn(Blob.prototype, 'arrayBuffer')
    const put = vi.spyOn(IDBObjectStore.prototype, 'put')
    vi.mocked(fetch).mockReset()
    const sent: Record<string, string> = {}
    vi.mocked(fetch).mockImplementationOnce(async (_url, init) => {
      const images = (init?.body as FormData).getAll('images') as File[]
      for (const image of images) sent[image.name] = await image.text()
      return jsonResponse({
        total: 2,
        successful: 2,
        failed: 0,
        results: [
          { filename: 'a.jpg', success: true },
          { filename: 'b.jpg', success: true },
        ],
      })
    })

    await manager.startDrain()

    const rewrites = put.mock.calls
      .map((call, i) => ({ record: call[0] as { status?: string }, order: put.mock.invocationCallOrder[i] }))
      .filter(({ record }) => record.status === 'uploading')
    expect(rewrites).toHaveLength(2)
    const queuedReads = read.mock.invocationCallOrder.filter(
      (order) => order < Math.min(...rewrites.map((r) => r.order))
    )
    expect(queuedReads).toHaveLength(2)
    expect(sent).toEqual({ 'a.jpg': 'abcd', 'b.jpg': 'efgh' })
  })

  it('retries a chunk whose stored file cannot be read, without sending it', async () => {
    await enqueueFiles([makeFile('a.jpg')], false)
    vi.spyOn(Blob.prototype, 'arrayBuffer').mockRejectedValue(
      new DOMException('The file could not be read', 'NotReadableError')
    )
    vi.mocked(fetch).mockReset()

    await manager.startDrain()

    expect(fetch).not.toHaveBeenCalled()
    const [record] = await getPendingUploads()
    expect(record.status).toBe('pending')
    expect(record.attempts).toBe(1)
    expect(record.lastError).toBe('The file could not be read')
  })

  it('is idempotent - a concurrent call while draining does not start a second loop', async () => {
    // isDraining is set synchronously before startDrain's first await, so
    // the guard doesn't depend on fetch timing - no need to hand-pause the
    // network call to prove it; two calls racing against an instantly
    // resolving mock is enough to show only one drain loop ever ran.
    await enqueueFiles([makeFile('a.jpg'), makeFile('b.jpg')], false)
    vi.mocked(fetch).mockResolvedValue(
      jsonResponse({
        total: 2,
        successful: 2,
        failed: 0,
        results: [
          { filename: 'a.jpg', success: true },
          { filename: 'b.jpg', success: true },
        ],
      })
    )

    // A prior test's backoff-driven retries can still be settling in the
    // background when this one starts (startDrain's retry loop isn't
    // cancellable) - clear the call count right before the actual
    // assertion window so only this test's own calls are counted.
    vi.mocked(fetch).mockClear()
    await Promise.all([manager.startDrain(), manager.startDrain()])

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('splits a chunk by byte budget, not just file count, to stay under nginx\'s body-size cap', async () => {
    // Three ~6MB files: the first two (12MB) fit under the 15MB budget, the
    // third would push it to 18MB, so it must land in its own request.
    const sixMb = 6 * 1024 * 1024
    await enqueueFiles(
      [
        makeSizedFile('a.jpg', sixMb),
        makeSizedFile('b.jpg', sixMb),
        makeSizedFile('c.jpg', sixMb),
      ],
      false
    )

    vi.mocked(fetch).mockReset()
    const chunkSizes: number[] = []
    vi.mocked(fetch).mockImplementation(async (_url, init) => {
      const formData = init?.body as FormData
      const files = formData.getAll('images')
      chunkSizes.push(files.length)
      return jsonResponse({
        total: files.length,
        successful: files.length,
        failed: 0,
        results: files.map((f) => ({ filename: (f as File).name, success: true })),
      })
    })

    await manager.startDrain()

    expect(await getPendingUploads()).toHaveLength(0)
    expect(chunkSizes).toEqual([2, 1])
  })

  it('chunks by the limit the features endpoint reports, without a rejected request first', async () => {
    manager.init(clientWithFeatures({ background_removal: false, max_bulk_upload_count: 2 }))
    await enqueueFiles(
      [makeFile('a.jpg'), makeFile('b.jpg'), makeFile('c.jpg'), makeFile('d.jpg')],
      false
    )
    vi.mocked(fetch).mockReset()
    const sentCounts: number[] = []
    vi.mocked(fetch).mockImplementation(async (_url, init) => {
      const names = (init?.body as FormData).getAll('upload_keys').map(String)
      sentCounts.push(names.length)
      return jsonResponse({
        total: names.length,
        successful: names.length,
        failed: 0,
        results: names.map((filename) => ({ filename, success: true })),
      })
    })

    await manager.startDrain()

    expect(await getPendingUploads()).toHaveLength(0)
    expect(sentCounts).toEqual([2, 2])
  })

  it('still drains when the features request fails', async () => {
    manager.init(new QueryClient())
    await enqueueFiles([makeFile('a.jpg')], false)
    vi.mocked(fetch).mockReset()
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (String(url).includes('/health/features')) throw new Error('offline')
      return jsonResponse({
        total: 1,
        successful: 1,
        failed: 0,
        results: [{ filename: 'a.jpg', success: true }],
      })
    })

    await manager.startDrain()

    expect(await getPendingUploads()).toHaveLength(0)
  })

  it('invalidates the items and analytics queries after each chunk', async () => {
    const queryClient = clientWithFeatures()
    const spy = vi.spyOn(queryClient, 'invalidateQueries')
    manager.init(queryClient)

    await enqueueFiles([makeFile('a.jpg')], false)
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 1,
        failed: 0,
        results: [{ filename: 'a.jpg', success: true }],
      })
    )

    await manager.startDrain()

    expect(spy).toHaveBeenCalledWith({ queryKey: ['items'] })
    expect(spy).toHaveBeenCalledWith({ queryKey: ['analytics'] })
  })
})

describe('photos of one item', () => {
  // Restoring the spy keeps its calls, and these tests count them.
  beforeEach(() => {
    vi.mocked(fetch).mockClear()
  })

  const names = (call: unknown[]) =>
    ((call[1] as RequestInit).body as FormData).getAll('images').map((f) => (f as File).name)
  const keys = (call: unknown[]) => ((call[1] as RequestInit).body as FormData).getAll('group_keys')

  function answerWith(result: (name: string) => object) {
    vi.mocked(fetch).mockImplementation(async (_url, init) => {
      const files = ((init as RequestInit).body as FormData).getAll('images') as File[]
      const results = files.map((f) => ({ filename: f.name, ...result(f.name) }))
      return jsonResponse({ total: files.length, successful: 0, failed: 0, results })
    })
  }

  it('go out together, main photo first, with an empty key for lone files', async () => {
    answerWith(() => ({ success: true }))
    await enqueueFiles(['main', 'back', 'label', 'other'].map(makeFile), false, ['g', 'g', 'g', undefined])

    await manager.startDrain()

    const [call, ...rest] = vi.mocked(fetch).mock.calls
    expect(rest).toEqual([])
    expect(names(call).filter((n) => n !== 'other')).toEqual(['main', 'back', 'label'])
    expect(keys(call).filter(Boolean)).toEqual(['g', 'g', 'g'])
    expect(keys(call)[names(call).indexOf('other')]).toBe('')
    expect(await getPendingUploads()).toEqual([])
  })

  it('leave group_keys out of a request without any', async () => {
    answerWith(() => ({ success: true }))
    await enqueueFiles([makeFile('a')], false)

    await manager.startDrain()

    expect(keys(vi.mocked(fetch).mock.calls[0])).toEqual([])
  })

  it('are never split to fit the size budget or the reported limit', async () => {
    manager.init(clientWithFeatures({ max_bulk_upload_count: 2 }))
    answerWith(() => ({ success: true }))
    const files = ['a', 'b', 'c'].map((n) => makeSizedFile(n, 6 * 1024 * 1024))
    await enqueueFiles([...files, makeFile('x'), makeFile('y')], false, ['g', 'g', 'g'])

    await manager.startDrain()

    const requests = vi.mocked(fetch).mock.calls.map((call) => names(call).sort())
    // The queue has no fixed order, so x and y go together or one on each side of the item.
    expect(requests).toContainEqual(['a', 'b', 'c'])
    expect(requests.flat().sort()).toEqual(['a', 'b', 'c', 'x', 'y'])
  })

  it('stay together when the server reports its limit only by refusing', async () => {
    const sent: string[][] = []
    vi.mocked(fetch).mockImplementation(async (_url, init) => {
      const body = (init as RequestInit).body as FormData
      const files = (body.getAll('images') as File[]).map((f) => f.name)
      const units = new Set(body.getAll('group_keys').map((k, i) => k || i)).size
      if (files.length > 2 && units > 1) {
        return jsonResponse({ error_code: 'BULK_LIMIT_EXCEEDED', params: { limit: 2 } }, false, 400)
      }
      sent.push([...files].sort())
      const results = files.map((filename) => ({ filename, success: true }))
      return jsonResponse({ total: files.length, successful: files.length, failed: 0, results })
    })
    await enqueueFiles(['a', 'b', 'c', 'x'].map(makeFile), false, ['g', 'g', 'g'])

    await manager.startDrain()

    expect(sent).toHaveLength(2)
    expect(sent).toContainEqual(['a', 'b', 'c'])
    expect(await getPendingUploads()).toEqual([])
  })

  it('are all retried when the user retries one of them, except a file that can never work', async () => {
    answerWith((name) =>
      name === 'bad'
        ? { success: false, error_code: 'unsupported_format' }
        : { success: false, error_code: 'processing_failed' }
    )
    await enqueueFiles(['main', 'bad', 'back'].map(makeFile), false, ['g', 'g', 'g'])
    await manager.startDrain()
    const back = (await getPendingUploads()).find((r) => r.filename === 'back')!
    vi.mocked(fetch).mockClear()
    answerWith(() => ({ success: true }))

    await manager.retry(back.id)

    await vi.waitFor(async () => expect((await getPendingUploads()).map((r) => r.filename)).toEqual(['bad']))
    expect(vi.mocked(fetch).mock.calls.map(names)).toEqual([['main', 'back']])
  })

  it('are settled together, so a closed tab cannot leave the extra photos behind', async () => {
    answerWith(() => ({ success: true }))
    await enqueueFiles(['a', 'b', 'c'].map(makeFile), false, ['g', 'g', 'g'])
    const sizes = new Set<number>()
    let isDraining = true
    const watch = (async () => {
      while (isDraining) sizes.add((await getPendingUploads()).length)
    })()

    await manager.startDrain()
    isDraining = false
    await watch

    sizes.forEach((size) => expect([0, 3]).toContain(size))
  })

  it('are given up together, even when they were tried a different number of times', async () => {
    vi.mocked(fetch).mockRejectedValue(new Error('offline'))
    const { staged } = await enqueueFiles(['a', 'b'].map(makeFile), false, ['g', 'g'])
    vi.useFakeTimers({ toFake: ['Date'] })
    try {
      for (let i = 0; i < 4; i++) await markRetryable(staged[0], 'offline')
      vi.setSystemTime(Date.now() + 60 * 60 * 1000)

      await manager.startDrain()

      const records = await getPendingUploads()
      expect(records.map((r) => r.terminal)).toEqual([true, true])
    } finally {
      vi.useRealTimers()
    }
  })

  it('wait for each other when only some are past their retry delay', async () => {
    vi.mocked(fetch).mockRejectedValueOnce(new Error('offline'))
    await enqueueFiles(['a', 'b'].map(makeFile), false, ['g', 'g'])
    vi.useFakeTimers({ toFake: ['Date'] })
    try {
      await manager.startDrain()
      const [first] = await getPendingUploads()
      vi.setSystemTime(Date.now() + 1000)
      await markUploading(first.id)
      vi.mocked(fetch).mockClear()

      await manager.startDrain()

      expect(fetch).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('are reported too large together when the item alone is refused with a 413', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse({}, false, 413))
    await enqueueFiles(['a', 'b'].map(makeFile), false, ['g', 'g'])

    await manager.startDrain()

    const { terminalRecords } = await manager.getState()
    expect(terminalRecords.map((r) => [r.errorCode, r.retryable])).toEqual([
      ['group_too_large', false],
      ['group_too_large', false],
    ])
  })
})

describe('failure classification', () => {
  function failedResponse(filename: string, error: string, error_code?: string) {
    return jsonResponse({
      total: 1,
      successful: 0,
      failed: 1,
      results: [{ filename, success: false, error, error_code }],
    })
  }

  it.each([
    ['too_large', 'too_large', false],
    ['unsupported_format', 'unsupported_format', false],
    ['duplicate', 'duplicate', false],
    ['invalid_image', 'invalid_image', false],
    ['processing_failed', 'processing_failed', true],
    [undefined, null, true],
  ])(
    'records the %s code as %s with retryable %s',
    async (code, errorCode, retryable) => {
      await enqueueFiles([makeFile('bad.jpg')], false)
      vi.mocked(fetch).mockResolvedValueOnce(failedResponse('bad.jpg', 'server text', code))

      await manager.startDrain()

      const [record] = (await manager.getState()).terminalRecords
      expect(record).toEqual(
        expect.objectContaining({
          filename: 'bad.jpg',
          lastError: 'server text',
          errorCode,
          retryable,
        })
      )
    }
  )

  it('fails a lone file rejected with 413 as too large without retrying it', async () => {
    await enqueueFiles([makeFile('huge.jpg')], false)
    vi.mocked(fetch).mockReset()
    vi.mocked(fetch).mockResolvedValue(jsonResponse({}, false, 413))

    await manager.startDrain()

    const state = await manager.getState()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(state.remaining).toBe(0)
    expect(state.terminalRecords).toEqual([
      expect.objectContaining({ filename: 'huge.jpg', errorCode: 'too_large', retryable: false }),
    ])
  })

  it('retryAll resends only the retryable failures', async () => {
    await enqueueFiles([makeFile('big.jpg'), makeFile('flaky.jpg')], false)
    vi.mocked(fetch).mockReset()
    vi.mocked(fetch).mockImplementationOnce(async (_url, init) => {
      const names = (init?.body as FormData).getAll('images').map((f) => (f as File).name)
      const results = names.map((filename) =>
        filename === 'big.jpg'
          ? { filename, success: false, error: 'too big', error_code: 'too_large' }
          : { filename, success: false, error: 'Failed', error_code: 'processing_failed' }
      )
      return jsonResponse({ total: 2, successful: 0, failed: 2, results })
    })
    await manager.startDrain()

    const sent: string[] = []
    vi.mocked(fetch).mockImplementation(async (_url, init) => {
      const names = (init?.body as FormData).getAll('images').map((f) => (f as File).name)
      sent.push(...names)
      return jsonResponse({
        total: names.length,
        successful: names.length,
        failed: 0,
        results: names.map((filename) => ({ filename, success: true })),
      })
    })
    await manager.retryAll()
    for (let i = 0; i < 10; i++) {
      await new Promise((r) => setTimeout(r, 0))
    }

    expect(sent).toEqual(['flaky.jpg'])
    const remaining = (await manager.getState()).terminalRecords
    expect(remaining.map((r) => r.filename)).toEqual(['big.jpg'])
  })
})

describe('backoff reschedule', () => {
  it('resumes on its own once the backoff window elapses, instead of wedging until an external trigger', async () => {
    // vi.useFakeTimers() would also stall fake-indexeddb's internal
    // scheduling (see upload-queue.test.ts), so this captures the real
    // setTimeout call and invokes its callback manually instead of waiting
    // out the real delay.
    const dateSpy = vi.spyOn(Date, 'now')
    const timeoutSpy = vi.spyOn(globalThis, 'setTimeout')
    try {
      let now = Date.now()
      dateSpy.mockImplementation(() => now)

      await enqueueFiles([makeFile('a.jpg')], false)
      vi.mocked(fetch).mockRejectedValueOnce(new Error('network down'))

      await manager.startDrain()
      let state = await manager.getState()
      expect(state.terminalRecords).toHaveLength(0)
      expect(state.remaining).toBe(1)
      // The drain loop must exit (not spin/sleep) once nothing is
      // immediately actionable, so the UI doesn't show a stuck spinner for
      // the whole backoff wait.
      expect(state.draining).toBe(false)

      const scheduled = timeoutSpy.mock.calls.find(
        ([, delay]) => typeof delay === 'number' && delay > 0
      )
      expect(scheduled).toBeDefined()
      const [callback] = scheduled!

      vi.mocked(fetch).mockResolvedValueOnce(
        jsonResponse({
          total: 1,
          successful: 1,
          failed: 0,
          results: [{ filename: 'a.jpg', success: true }],
        })
      )
      now += 5000 // past the one-attempt backoff window the timer was armed for

      // Nothing external calls startDrain() here - only the manager's own
      // reschedule, fired by invoking the timer callback it armed.
      ;(callback as () => void)()
      for (let i = 0; i < 10; i++) {
        await new Promise((r) => setTimeout(r, 0))
      }

      expect(await getPendingUploads()).toHaveLength(0)
    } finally {
      dateSpy.mockRestore()
      timeoutSpy.mockRestore()
    }
  })
})

describe('retry/dismiss actions', () => {
  it('retry() clears terminal state and re-drains a single record', async () => {
    await enqueueFiles([makeFile('bad.jpg')], false)
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 0,
        failed: 1,
        results: [{ filename: 'bad.jpg', success: false, error: 'transient' }],
      })
    )
    await manager.startDrain()
    const [{ id }] = (await manager.getState()).terminalRecords

    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 1,
        failed: 0,
        results: [{ filename: 'bad.jpg', success: true }],
      })
    )
    await manager.retry(id)
    // retry() kicks off startDrain() without awaiting it (a UI action
    // shouldn't block on the network) - give the background chain enough
    // ticks to reach fetch, resolve, and settle the record.
    for (let i = 0; i < 10; i++) {
      await new Promise((r) => setTimeout(r, 0))
    }

    expect(await getPendingUploads()).toHaveLength(0)
  })

  it('cancelAll clears a stuck non-terminal record, which has no other recovery path', async () => {
    // A record left in 'pending'/'uploading' never becomes terminal on its
    // own (e.g. a durable write that silently failed to land) - dismissAll
    // only touches terminalRecords, so cancelAll is the only way out.
    await enqueueFiles([makeFile('stuck.jpg')], false)
    const [record] = await getPendingUploads()
    await markUploading(record.id)
    expect((await manager.getState()).remaining).toBe(1)

    await manager.cancelAll()

    expect(await getPendingUploads()).toHaveLength(0)
  })

  it('dismissAll removes every terminal record without retrying', async () => {
    await enqueueFiles([makeFile('bad.jpg')], false)
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        total: 1,
        successful: 0,
        failed: 1,
        results: [{ filename: 'bad.jpg', success: false, error: 'bad' }],
      })
    )
    await manager.startDrain()
    expect((await manager.getState()).terminalRecords).toHaveLength(1)

    await manager.dismissAll()

    expect(await getPendingUploads()).toHaveLength(0)
  })
})
