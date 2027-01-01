import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BackupCard } from '@/components/backup-card'
import { saveBlob } from '@/lib/download'

vi.mock('@/components/restore-backup', () => ({ RestoreBackup: () => null }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/lib/download', () => ({ saveBlob: vi.fn() }))

const fetchMock = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => vi.unstubAllGlobals())

function clickDownload() {
  render(<BackupCard />)
  fireEvent.click(screen.getByRole('button'))
}

describe('BackupCard', () => {
  it('saves the archive under the name the server gives it', async () => {
    fetchMock.mockResolvedValue(
      new Response('zip', {
        headers: { 'Content-Disposition': 'attachment; filename="wardrowbe-backup-2026-12-31.zip"' },
      })
    )
    clickDownload()

    expect(screen.getByRole('button')).toBeDisabled()
    await waitFor(() => expect(saveBlob).toHaveBeenCalled())
    const [blob, filename] = vi.mocked(saveBlob).mock.calls[0]
    expect(filename).toBe('wardrowbe-backup-2026-12-31.zip')
    expect(blob.size).toBe(3)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/users/me/backup')
    await waitFor(() => expect(screen.getByRole('button')).toBeEnabled())
  })

  it('saves nothing when the download breaks off halfway', async () => {
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(new Uint8Array([1]))
        controller.error(new TypeError('terminated'))
      },
    })
    fetchMock.mockResolvedValue(new Response(body))
    clickDownload()

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(saveBlob).not.toHaveBeenCalled()
    expect(screen.getByRole('button')).toBeEnabled()
  })
})
