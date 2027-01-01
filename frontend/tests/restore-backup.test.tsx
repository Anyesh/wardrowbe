import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RestoreBackup } from '@/components/restore-backup'
import { api, ApiError, NetworkError } from '@/lib/api'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }))
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), putBlob: vi.fn() },
}))

const RESTORE = '/users/me/backup/restore'
const preview = {
  backup: { created_at: '2026-12-31T10:00:00+00:00', items: 2, outfits: 1, photos: 6, missing_photos: 0 },
  current: { items: 5, outfits: 3 },
  new: { items: 1, outfits: 1 },
}
const client = new QueryClient()

function chooseFile(content = 'abcdefgh') {
  render(
    <QueryClientProvider client={client}>
      <RestoreBackup />
    </QueryClientProvider>
  )
  const input = document.querySelector('input[type=file]') as HTMLInputElement
  fireEvent.change(input, { target: { files: [new File([content], 'backup.zip')] } })
}

const applied = () =>
  vi.mocked(api.post).mock.calls.filter(([url]) => String(url).endsWith('/apply'))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.post).mockImplementation(async (url) =>
    url === RESTORE ? { upload_id: 'up', chunk_size: 3 } : { added: null }
  )
  vi.mocked(api.putBlob).mockResolvedValue(undefined)
  vi.mocked(api.get).mockResolvedValue(preview)
  vi.mocked(api.delete).mockResolvedValue(undefined)
})

describe('RestoreBackup', () => {
  it('uploads in chunks, and restores only once the user confirms', async () => {
    client.setQueryData(['items'], ['old'])
    chooseFile()

    await screen.findByRole('alertdialog')
    expect(api.post).toHaveBeenCalledWith(RESTORE, { size: 8 })
    expect(vi.mocked(api.putBlob).mock.calls.map(([url, blob]) => [url, blob.size])).toEqual([
      [`${RESTORE}/up/content?offset=0`, 3],
      [`${RESTORE}/up/content?offset=3`, 3],
      [`${RESTORE}/up/content?offset=6`, 2],
    ])
    expect(applied()).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: 'confirmMerge' }))
    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    expect(applied()).toEqual([[`${RESTORE}/up/apply`, { mode: 'merge' }]])
    expect(client.getQueryData(['items'])).toBeUndefined()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  })

  it('does not call a restore failed when the connection drops', async () => {
    chooseFile()
    await screen.findByRole('alertdialog')
    vi.mocked(api.post).mockRejectedValueOnce(new NetworkError('unreachable'))
    fireEvent.click(screen.getByRole('button', { name: 'confirmMerge' }))

    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith('unknownOutcome', expect.anything())
    )
    expect(toast.error).not.toHaveBeenCalled()
    expect(api.delete).not.toHaveBeenCalled()
  })

  it('warns about the loss before a replacement is even chosen', async () => {
    chooseFile()
    await screen.findByRole('alertdialog')
    expect(screen.getByText('replaceLoses')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: /replace/ }))
    fireEvent.click(screen.getByRole('button', { name: 'confirmReplace' }))
    await waitFor(() => expect(applied()).toEqual([[`${RESTORE}/up/apply`, { mode: 'replace' }]]))
  })

  it('has nothing to confirm when a merge would add nothing', async () => {
    vi.mocked(api.get).mockResolvedValue({ ...preview, new: { items: 0, outfits: 0 } })
    chooseFile()
    await screen.findByText('nothingNew')
    expect(screen.getByRole('button', { name: 'confirmMerge' })).toBeDisabled()
  })

  it('proposes a full restore, without a warning, for an empty account', async () => {
    vi.mocked(api.get).mockResolvedValue({ ...preview, current: { items: 0, outfits: 0 } })
    chooseFile()
    await screen.findByText('replaceEmpty')
    expect(screen.queryByText('replaceLoses')).toBeNull()
    expect(screen.getByRole('radio', { name: /replace/ })).toBeChecked()
    expect(screen.getByRole('button', { name: 'confirmRestore' })).toBeEnabled()
  })

  it('discards the upload and restores nothing when cancelled', async () => {
    chooseFile()
    await screen.findByRole('alertdialog')
    fireEvent.click(screen.getByRole('button', { name: /cancel/i }))

    await waitFor(() => expect(api.delete).toHaveBeenCalledWith(RESTORE))
    expect(applied()).toHaveLength(0)
  })

  it('sends a chunk again after a network error, but not after a refusal', async () => {
    vi.mocked(api.putBlob).mockRejectedValueOnce(new NetworkError('unreachable'))
    chooseFile('abc')
    await screen.findByRole('alertdialog')
    expect(api.putBlob).toHaveBeenCalledTimes(2)
  })

  it('shows why a file was refused', async () => {
    vi.mocked(api.get).mockRejectedValue(new ApiError('bad', 400, { error_code: 'BACKUP_INVALID' }))
    chooseFile()
    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(api.delete).toHaveBeenCalledWith(RESTORE)
    expect(api.putBlob).toHaveBeenCalledTimes(3)
  })
})
