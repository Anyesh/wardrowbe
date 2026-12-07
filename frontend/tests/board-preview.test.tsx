import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const loadCutout = vi.hoisted(() => vi.fn(() => new Promise(() => {})));
vi.mock('@/lib/studio/cutout', () => ({ loadCutout }));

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

  it('waits until the board scrolls into view before loading photos', () => {
    loadCutout.mockClear();
    render(<BoardPreview items={items} label="Below the fold" />);
    expect(loadCutout).not.toHaveBeenCalled();
  });
});
