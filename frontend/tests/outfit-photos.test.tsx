import { fireEvent, render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { describe, expect, it, vi } from 'vitest'

const setPhoto = vi.hoisted(() => vi.fn())
const removePhoto = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-studio', () => ({
  useSetOutfitPhoto: () => ({ mutate: setPhoto, isPending: false }),
  useRemoveOutfitPhoto: () => ({ mutate: removePhoto, isPending: false }),
}))
vi.mock('@/lib/errors', () => ({ useDescribeError: () => (_: unknown, fallback: string) => fallback }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.unmock('next-intl')

import outfits from '@/messages/en/outfits.json'
import { OutfitPhotos } from '@/components/outfits/outfit-photos'
import type { Outfit } from '@/lib/types'

function renderPhotos(photos: Partial<Outfit>) {
  const outfit = { id: 'o1', ...photos } as Outfit
  render(
    <NextIntlClientProvider locale="en" messages={{ outfits }}>
      <OutfitPhotos outfit={outfit} title="Brooklyn 98" />
    </NextIntlClientProvider>
  )
}

describe('OutfitPhotos', () => {
  it('offers both photos when the outfit has neither', () => {
    renderPhotos({})
    expect(screen.getByRole('button', { name: /Add a photo of the look laid out/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Add a photo wearing it/ })).toBeInTheDocument()
  })

  it('shows the worn photo to the right of the laid-out one', () => {
    renderPhotos({ photo_url: '/look.jpg', worn_photo_url: '/worn.jpg' })
    const images = screen.getAllByRole('img')
    expect(images.map((img) => img.getAttribute('alt'))).toEqual([
      'Photo of Brooklyn 98',
      'Brooklyn 98, worn',
    ])
  })

  it('uploads a chosen photo as the kind of its slot', () => {
    renderPhotos({ photo_url: '/look.jpg' })
    const file = new File(['x'], 'me.jpg', { type: 'image/jpeg' })
    fireEvent.change(screen.getByTestId('outfit-photo-input-worn'), { target: { files: [file] } })
    expect(setPhoto).toHaveBeenCalledWith({ id: 'o1', kind: 'worn', file }, expect.anything())
  })

  it('removes a photo only once confirmed', () => {
    renderPhotos({ worn_photo_url: '/worn.jpg' })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    const button = screen.getByRole('button', { name: 'Remove photo' })
    fireEvent.click(button)
    expect(removePhoto).not.toHaveBeenCalled()
    fireEvent.click(button)
    expect(removePhoto).toHaveBeenCalledWith({ id: 'o1', kind: 'worn' }, expect.anything())
    confirm.mockRestore()
  })
})
