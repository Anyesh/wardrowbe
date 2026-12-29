import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const create = vi.hoisted(() => vi.fn());
const setPhoto = vi.hoisted(() => vi.fn());
const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }));
const push = vi.hoisted(() => vi.fn());
const clearDraft = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock('sonner', () => ({ toast }));
vi.mock('@/lib/studio/draft-storage', () => ({
  clearDraft,
  loadDraft: () => null,
  saveDraft: vi.fn(),
}));
vi.mock('@/lib/hooks/use-outfits', () => ({
  useOutfit: () => ({ data: undefined, isLoading: false, isError: false, error: null }),
}));
vi.mock('@/lib/hooks/use-items', () => ({ useItems: () => ({ data: undefined }) }));
vi.mock('@/lib/hooks/use-studio', () => ({
  useCreateStudioOutfit: () => ({ mutateAsync: create, isPending: false }),
  usePatchOutfit: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSetOutfitPhoto: () => ({ mutateAsync: setPhoto, isPending: false }),
  useRemoveOutfitPhoto: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock('@/lib/hooks/use-user', () => ({ useUserToday: () => () => '2026-12-18' }));
vi.mock('@/lib/studio/use-board-background-removal', () => ({
  useBoardBackgroundRemoval: () => ({ start: null, removing: [] }),
}));
vi.mock('@/components/studio/canvas-panel', () => ({ CanvasPanel: () => null }));
vi.mock('@/components/studio/details-panel', () => ({
  DetailsPanel: ({ onOccasionChange }: { onOccasionChange: (o: string) => void }) => (
    <button onClick={() => onOccasionChange('casual')}>casual</button>
  ),
}));
vi.mock('@/components/shared/clone-to-lookbook-dialog', () => ({
  CloneToLookbookDialog: () => null,
}));
vi.mock('@/components/shared/item-picker', () => ({
  ItemPicker: ({ onToggle }: { onToggle: (item: unknown) => void }) => (
    <button onClick={() => onToggle({ id: 'i1', type: 'shirt' })}>pick shirt</button>
  ),
}));

import StudioEditorPage from '@/app/dashboard/outfits/new/page';

const file = new File(['x'], 'look.jpg', { type: 'image/jpeg' });

function saveWithPhoto() {
  render(<StudioEditorPage />);
  fireEvent.change(screen.getByTestId('outfit-photo-input'), { target: { files: [file] } });
  fireEvent.click(screen.getByText('pick shirt'));
  fireEvent.click(screen.getByText('casual'));
  fireEvent.click(screen.getByRole('button', { name: 'new.wearToday' }));
}

beforeEach(() => {
  vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => 'blob:photo');
  URL.revokeObjectURL = vi.fn();
  create.mockResolvedValue({ id: 'o1' });
});

describe('saving an outfit with a photo', () => {
  it('drops the draft before the upload, so closing the page then cannot save it twice', async () => {
    setPhoto.mockReturnValue(new Promise(() => {}));
    saveWithPhoto();
    await waitFor(() =>
      expect(setPhoto).toHaveBeenCalledWith({ id: 'o1', kind: 'look', file })
    );
    expect(clearDraft).toHaveBeenCalled();
  });

  it('says so and still leaves the page when only the photo failed', async () => {
    setPhoto.mockRejectedValue(new Error('too large'));
    saveWithPhoto();
    await waitFor(() => expect(push).toHaveBeenCalledWith('/dashboard/outfits?filter=worn'));
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(create).toHaveBeenCalledTimes(1);
  });
});
