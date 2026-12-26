'use client';

import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import dynamic from 'next/dynamic';
import { BringToFront, Eraser, Loader2, SendToBack, Trash2, X } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { useRoleLabel, useTypeLabel } from '@/lib/hooks/use-translated-constants';
import {
  BOARD_ASPECT,
  isBack,
  isFront,
  type BoardLayout,
  type BoardPlacement,
} from '@/lib/studio/board-layout';
import { ITEM_ROLE } from '@/lib/studio/canonical-order';
import type { PhotoBackground } from '@/lib/studio/cutout';
import type { StudioItem } from '@/lib/studio/editor-state';
import { cn } from '@/lib/utils';

// Konva draws on a <canvas> and needs the browser, so the board never renders on the server.
const OutfitBoard = dynamic(
  () => import('@/components/studio/outfit-board').then((m) => m.OutfitBoard),
  { ssr: false }
);

const MAX_BOARD_WIDTH = 720;
const MIN_BOARD_WIDTH = 280;
// Room kept for the page header and the hint under the board, so that the whole
// board stays on screen while a garment is dragged from top to bottom.
const BOARD_VERTICAL_MARGIN = 160;
const NUDGE = 0.01;
const NUDGE_LARGE = 0.05;

type PlacementChange = Partial<Omit<BoardPlacement, 'z'>>;

interface CanvasPanelProps {
  items: StudioItem[];
  layout?: BoardLayout;
  onRemove: (itemId: string) => void;
  onPlace?: (itemId: string, placement: PlacementChange) => void;
  onRestack?: (itemId: string, direction: 1 | -1) => void;
  /** Garments placed automatically, which the board moves wholly onto itself. */
  unfitted?: string[];
  onFit?: (itemId: string, placement: Pick<BoardPlacement, 'cx' | 'cy'>) => void;
  /** Offered for a garment whose photo is not on white; absent when the server cannot
   * remove backgrounds. */
  onRemoveBackground?: (item: StudioItem) => void;
  /** Garments whose background the server is removing now. */
  removingBackground?: string[];
}

function useElementWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

function useViewportHeight() {
  const [height, setHeight] = useState(0);
  useEffect(() => {
    const update = () => setHeight(window.innerHeight);
    update();
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);
  return height;
}

export function CanvasPanel({
  items,
  layout = {},
  onRemove,
  onPlace = () => {},
  onRestack = () => {},
  unfitted,
  onFit,
  onRemoveBackground,
  removingBackground = [],
}: CanvasPanelProps) {
  const typeLabel = useTypeLabel();
  const t = useTranslations('outfits.canvas');
  const roleName = useRoleLabel();
  const roleLabel = (type: string) => {
    const role = ITEM_ROLE[type];
    return role ? roleName(role) : typeLabel(type);
  };
  const itemLabel = (item: StudioItem) => item.name || typeLabel(item.type);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [frameRef, frameWidth] = useElementWidth<HTMLDivElement>();
  const viewportHeight = useViewportHeight();
  const fitsViewport = viewportHeight
    ? Math.max(MIN_BOARD_WIDTH, (viewportHeight - BOARD_VERTICAL_MARGIN) * BOARD_ASPECT)
    : MAX_BOARD_WIDTH;
  const boardWidth = Math.floor(Math.min(frameWidth, MAX_BOARD_WIDTH, fitsViewport));
  const boardHeight = Math.floor(boardWidth / BOARD_ASPECT);

  const selected = items.find((i) => i.id === selectedId) ?? null;
  // Garments whose photo is not on white: the board either kept the background or cut out
  // one of another colour, which the photo in the wardrobe still shows.
  const [notOnWhite, setNotOnWhite] = useState<ReadonlySet<string>>(new Set());
  const handleCutout = useCallback((itemId: string, background: PhotoBackground) => {
    const onWhite = background === 'white';
    setNotOnWhite((ids) => {
      if (ids.has(itemId) === !onWhite) return ids;
      const next = new Set(ids);
      if (onWhite) next.delete(itemId);
      else next.add(itemId);
      return next;
    });
  }, []);
  const selectedRemoving = !!selected && removingBackground.includes(selected.id);
  const offerRemoval =
    !!selected && !!onRemoveBackground && (notOnWhite.has(selected.id) || selectedRemoving);

  useEffect(() => {
    if (selectedId && !items.some((i) => i.id === selectedId)) setSelectedId(null);
  }, [items, selectedId]);

  const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!selected) return;
    const placement = layout[selected.id];
    const step = e.shiftKey ? NUDGE_LARGE : NUDGE;
    const moves: Record<string, PlacementChange> = placement
      ? {
          ArrowLeft: { cx: placement.cx - step },
          ArrowRight: { cx: placement.cx + step },
          ArrowUp: { cy: placement.cy - step },
          ArrowDown: { cy: placement.cy + step },
        }
      : {};
    if (moves[e.key]) {
      e.preventDefault();
      onPlace(selected.id, moves[e.key]);
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault();
      onRemove(selected.id);
    } else if (e.key === 'Escape') {
      setSelectedId(null);
    }
  };

  const toolButton =
    'rounded-md p-2 text-neutral-700 hover:bg-neutral-100 disabled:opacity-30 disabled:hover:bg-transparent focus:outline-none focus-visible:ring-2 focus-visible:ring-primary';

  return (
    <div className="space-y-3">
      <div ref={frameRef} className="w-full">
        <div
          className="relative overflow-hidden rounded-lg border bg-white outline-none focus-visible:ring-2 focus-visible:ring-primary"
          style={{
            width: boardWidth || '100%',
            aspectRatio: `${BOARD_ASPECT}`,
          }}
          tabIndex={items.length > 0 ? 0 : -1}
          role="group"
          aria-label={t('boardLabel')}
          onKeyDown={handleKeyDown}
        >
          {boardWidth > 0 && (
            <OutfitBoard
              items={items}
              layout={layout}
              width={boardWidth}
              height={boardHeight}
              selectedId={selectedId}
              onSelect={setSelectedId}
              onPlace={onPlace}
              unfitted={unfitted}
              onFit={onFit}
              onCutout={handleCutout}
            />
          )}

          {items.length === 0 && (
            <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-6">
              <p className="text-center text-sm text-neutral-500">{t('empty')}</p>
            </div>
          )}

          {selected && (
            <div className="absolute bottom-3 right-3 flex flex-col gap-1 rounded-lg border border-neutral-200 bg-white/95 p-1 shadow-sm">
              <button
                type="button"
                className={toolButton}
                onClick={() => onRestack(selected.id, 1)}
                disabled={isFront(layout, selected.id)}
                aria-label={t('bringForward', { name: itemLabel(selected) })}
                title={t('bringForward', { name: itemLabel(selected) })}
              >
                <BringToFront className="h-4 w-4" />
              </button>
              <button
                type="button"
                className={toolButton}
                onClick={() => onRestack(selected.id, -1)}
                disabled={isBack(layout, selected.id)}
                aria-label={t('sendBackward', { name: itemLabel(selected) })}
                title={t('sendBackward', { name: itemLabel(selected) })}
              >
                <SendToBack className="h-4 w-4" />
              </button>
              {offerRemoval && (
                <button
                  type="button"
                  className={toolButton}
                  onClick={() => onRemoveBackground?.(selected)}
                  disabled={selectedRemoving}
                  aria-label={t('removeBackground', { name: itemLabel(selected) })}
                  title={t('removeBackground', { name: itemLabel(selected) })}
                >
                  {selectedRemoving ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Eraser className="h-4 w-4" />
                  )}
                </button>
              )}
              <button
                type="button"
                className={toolButton}
                onClick={() => onRemove(selected.id)}
                aria-label={t('removeItem', { name: itemLabel(selected) })}
                title={t('removeItem', { name: itemLabel(selected) })}
              >
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          )}
        </div>
      </div>

      {items.length > 0 && (
        <>
          <p className="text-xs text-muted-foreground" aria-live="polite">
            {removingBackground.length > 0 ? t('removingBackground') : t('hint')}
          </p>
          {/* The board is a <canvas>: this list names every garment for screen readers and
              reaches one hidden behind the others. */}
          <ul className="flex flex-wrap gap-2">
            {items.map((item) => (
              <li
                key={item.id}
                className={cn(
                  'flex items-center rounded-full border text-xs',
                  item.id === selectedId ? 'border-primary bg-primary/10' : 'bg-background'
                )}
              >
                <button
                  type="button"
                  className="rounded-l-full py-1 pl-3 pr-1 capitalize focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                  onClick={() => setSelectedId(item.id)}
                  aria-pressed={item.id === selectedId}
                  aria-label={t('selectItem', { role: roleLabel(item.type), name: itemLabel(item) })}
                  title={itemLabel(item)}
                >
                  {roleLabel(item.type)}
                </button>
                <button
                  type="button"
                  className="rounded-r-full p-1 pr-2 text-muted-foreground hover:text-destructive focus:outline-none focus-visible:ring-2 focus-visible:ring-destructive/50"
                  onClick={() => onRemove(item.id)}
                  aria-label={t('removeItem', { name: itemLabel(item) })}
                >
                  <X className="h-3 w-3" />
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
