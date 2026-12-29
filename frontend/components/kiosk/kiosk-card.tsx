'use client';

import { BoardPreview } from '@/components/studio/board-preview';
import { OutfitSeasons } from '@/components/studio/season-chips';
import { useOutfitTitle } from '@/lib/hooks/use-outfit-title';
import { useOccasionLabel } from '@/lib/hooks/use-translated-constants';
import type { Outfit } from '@/lib/types';

interface KioskCardProps {
  outfit: Outfit;
  onOpen: () => void;
}

export function KioskCard({ outfit, onOpen }: KioskCardProps) {
  const title = useOutfitTitle()(outfit);
  const occasionLabel = useOccasionLabel();
  return (
    <button
      type="button"
      onClick={onOpen}
      className="block w-full overflow-hidden rounded-lg border bg-card text-left text-card-foreground shadow-sm transition-transform active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <BoardPreview items={outfit.items} label={title} quality="thumbnail" />
      <span className="block space-y-1 p-3">
        <span className="block truncate font-semibold">{title}</span>
        <span className="flex items-center justify-between gap-2 text-sm text-muted-foreground">
          <span className="truncate">{occasionLabel(outfit.occasion)}</span>
          <OutfitSeasons seasons={outfit.seasons} variant="icons" className="shrink-0" />
        </span>
      </span>
    </button>
  );
}
