import { fireEvent, render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { describe, expect, it, vi } from 'vitest'

import outfits from '@/messages/en/outfits.json'
import { PhotoPanel } from '@/components/studio/photo-panel'

vi.unmock('next-intl')

function renderPanel(props: Partial<Parameters<typeof PhotoPanel>[0]> = {}) {
  const handlers = { onChoose: vi.fn(), onRemove: vi.fn(), onPoint: vi.fn() }
  render(
    <NextIntlClientProvider locale="en" messages={{ outfits }}>
      <PhotoPanel photoUrl="/look.jpg" point={null} pins={[]} {...handlers} {...props} />
    </NextIntlClientProvider>
  )
  return handlers
}

describe('PhotoPanel', () => {
  it('offers to add a photo when the outfit has none', () => {
    const { onChoose } = renderPanel({ photoUrl: null })
    expect(screen.getByText('Add a photo of the outfit')).toBeInTheDocument()

    const file = new File(['x'], 'look.jpg', { type: 'image/jpeg' })
    fireEvent.change(screen.getByTestId('outfit-photo-input'), { target: { files: [file] } })
    expect(onChoose).toHaveBeenCalledWith(file)
  })

  it('reports the tapped spot as fractions of the photo', () => {
    const { onPoint } = renderPanel()
    const photo = screen.getByTestId('outfit-photo')
    photo.getBoundingClientRect = () =>
      ({ left: 100, top: 50, width: 200, height: 400, right: 300, bottom: 450 }) as DOMRect

    fireEvent.click(photo, { clientX: 150, clientY: 350 })

    expect(onPoint).toHaveBeenCalledWith({ cx: 0.25, cy: 0.75 })
  })

  it('asks for the garment once a spot is picked, and can drop the spot', () => {
    const { onPoint } = renderPanel({ point: { cx: 0.5, cy: 0.5 } })
    expect(screen.getByText('Now pick that garment from your wardrobe')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Spot picked in the photo' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onPoint).toHaveBeenCalledWith(null)
  })

  it('marks the garments put on the board from the photo', () => {
    renderPanel({
      pins: [{ itemId: 'j', at: { cx: 0.2, cy: 0.6 }, name: 'Jeans', thumbnailUrl: null }],
    })
    const pin = screen.getByRole('img', { name: 'Jeans in the photo' })
    expect(pin.style.left).toBe('20%')
    expect(pin.style.top).toBe('60%')
  })

  it('says the photo will still be saved when the browser cannot show it', () => {
    renderPanel()
    fireEvent.error(screen.getByAltText('Photo of the outfit'))
    expect(screen.getByText(/can't be shown here/)).toBeInTheDocument()
  })
})
