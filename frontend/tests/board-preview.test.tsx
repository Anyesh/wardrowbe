import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const loadCutout = vi.hoisted(() => vi.fn(() => new Promise(() => {})));
vi.mock('@/lib/studio/cutout', () => ({ loadCutout }));
// Stable across renders, as the real hook is.
vi.mock('@/lib/hooks/use-translated-constants', () => {
  const typeLabel = (type: string) => type;
  return { useTypeLabel: () => typeLabel };
});
const nameTile = vi.hoisted(() => vi.fn(() => document.createElement('canvas')));
vi.mock('@/lib/studio/name-tile', () => ({ nameTile }));

import { BoardPreview } from '@/components/studio/board-preview';

const items = [
  { id: 't', type: 't-shirt', thumbnail_url: '/t-thumb.jpg', medium_url: '/t-medium.jpg' },
  { id: 'j', type: 'jeans', image_url: '/j.jpg', board: { cx: 0.5, cy: 0.6, w: 0.4, z: 0 } },
];

describe('BoardPreview', () => {
  it('names the outfit picture for screen readers', () => {
    render(<BoardPreview items={items} label="Friday brunch" />);
    expect(screen.getByRole('img', { name: 'Friday brunch' })).toBeTruthy();
  });

  it('loads small photos on cards and medium ones elsewhere', () => {
    // The board comes into view at once.
    vi.stubGlobal(
      'IntersectionObserver',
      vi.fn().mockImplementation(function (callback: IntersectionObserverCallback) {
        return {
          observe: () => callback([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver),
          disconnect: vi.fn(),
        };
      })
    );
    loadCutout.mockClear();
    render(<BoardPreview items={items} label="Card" quality="thumbnail" />);
    expect(loadCutout.mock.calls.map((c) => (c as unknown[])[0])).toEqual(['/t-thumb.jpg', '/j.jpg']);

    loadCutout.mockClear();
    render(<BoardPreview items={items} label="Detail" />);
    expect(loadCutout.mock.calls.map((c) => (c as unknown[])[0])).toEqual(['/t-medium.jpg', '/j.jpg']);
    vi.unstubAllGlobals();
  });

  it('shows the name of a garment whose photo is missing or cannot be loaded', async () => {
    loadCutout.mockClear();
    loadCutout.mockRejectedValueOnce(new Error('gone'));
    vi.stubGlobal('IntersectionObserver', undefined);
    render(
      <BoardPreview
        items={[
          { id: 'a', type: 'jeans', name: 'Blue jeans', image_url: '/gone.jpg' },
          { id: 'b', type: 'shirt' },
        ]}
        label="Missing photos"
      />
    );
    await waitFor(() => expect(nameTile).toHaveBeenCalledTimes(2));
    expect(nameTile.mock.calls.map((c) => (c as unknown[])[0]).sort()).toEqual(['Blue jeans', 'shirt']);
    vi.unstubAllGlobals();
  });

  it('waits until the board scrolls into view before loading photos', () => {
    loadCutout.mockClear();
    render(<BoardPreview items={items} label="Below the fold" />);
    expect(loadCutout).not.toHaveBeenCalled();
  });
});
