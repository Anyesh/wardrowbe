import { BoardPreview } from '@/components/studio/board-preview';
import type { Outfit } from '@/lib/types';

/**
 * The outfit's board as large as the space allows. Sized from both sides of that space (80cqh is
 * the board's 4:5), because a full height with a capped width would squash the garments.
 */
export function KioskBoard({ outfit, title }: { outfit: Outfit; title: string }) {
  return (
    <span className="flex h-full w-full items-center justify-center [container-type:size]">
      <BoardPreview items={outfit.items} label={title} className="w-[min(100cqw,80cqh)]" />
    </span>
  );
}
