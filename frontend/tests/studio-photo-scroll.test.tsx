import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import StudioEditorPage from '@/app/dashboard/outfits/new/page';

vi.mock('@/lib/hooks/use-outfits', () => ({
  useOutfit: () => ({ data: undefined, isLoading: false, isError: false, error: null }),
}));
vi.mock('@/lib/hooks/use-items', () => ({ useItems: () => ({ data: undefined }) }));
vi.mock('@/lib/hooks/use-studio', () => {
  const mutation = () => ({ mutateAsync: vi.fn(), isPending: false });
  return {
    useCreateStudioOutfit: mutation,
    usePatchOutfit: mutation,
    useSetOutfitPhoto: mutation,
    useRemoveOutfitPhoto: mutation,
  };
});
vi.mock('@/lib/hooks/use-user', () => ({ useUserToday: () => () => '2026-12-18' }));
vi.mock('@/lib/studio/use-board-background-removal', () => ({
  useBoardBackgroundRemoval: () => ({ start: null, removing: [] }),
}));
vi.mock('@/components/studio/canvas-panel', () => ({ CanvasPanel: () => null }));
vi.mock('@/components/studio/details-panel', () => ({ DetailsPanel: () => null }));
vi.mock('@/components/shared/clone-to-lookbook-dialog', () => ({
  CloneToLookbookDialog: () => null,
}));
vi.mock('@/components/shared/item-picker', () => ({
  ItemPicker: ({ onToggle }: { onToggle: (item: unknown) => void }) => (
    <button onClick={() => onToggle({ id: 'i1', type: 'shirt' })}>pick shirt</button>
  ),
}));
vi.mock('@/components/studio/photo-panel', () => ({
  PhotoPanel: ({ onPoint }: { onPoint: (point: unknown) => void }) => (
    <button onClick={() => onPoint({ cx: 0.5, cy: 0.5 })}>tap photo</button>
  ),
}));

const scrolledTo: string[] = [];
const matchMedia = window.matchMedia;

function setSideBySide(sideBySide: boolean) {
  window.matchMedia = vi.fn().mockReturnValue({ matches: sideBySide });
}

beforeEach(() => {
  scrolledTo.length = 0;
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolledTo.push(this.querySelector('h2')?.textContent ?? '');
  };
});

afterEach(() => {
  window.matchMedia = matchMedia;
});

describe('placing garments from the photo', () => {
  it('goes to the wardrobe and back when they are stacked, as on a phone', () => {
    setSideBySide(false);
    render(<StudioEditorPage />);

    fireEvent.click(screen.getByText('tap photo'));
    expect(scrolledTo).toEqual(['new.tabs.yourWardrobe']);
    fireEvent.click(screen.getByText('pick shirt'));
    expect(scrolledTo).toEqual(['new.tabs.yourWardrobe', 'photo.title']);
  });

  it('stays put when a garment is picked without a spot in the photo', () => {
    setSideBySide(false);
    render(<StudioEditorPage />);
    fireEvent.click(screen.getByText('pick shirt'));
    expect(scrolledTo).toEqual([]);
  });

  it('stays put when the photo and the wardrobe are side by side', () => {
    setSideBySide(true);
    render(<StudioEditorPage />);
    fireEvent.click(screen.getByText('tap photo'));
    fireEvent.click(screen.getByText('pick shirt'));
    expect(scrolledTo).toEqual([]);
  });
});
