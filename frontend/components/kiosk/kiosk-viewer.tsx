'use client';

import { useRef, useState, type ReactNode } from 'react';
import * as DialogPrimitive from '@radix-ui/react-dialog';
import { ChevronLeft, ChevronRight, Shirt, X } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { KioskBoard } from '@/components/kiosk/kiosk-board';
import { OutfitSeasons } from '@/components/studio/season-chips';
import { Badge } from '@/components/ui/badge';
import { useOutfitTitle } from '@/lib/hooks/use-outfit-title';
import { useOccasionLabel, useTypeLabel } from '@/lib/hooks/use-translated-constants';
import { outfitPictures, type OutfitView } from '@/lib/outfits/kiosk-views';
import type { Outfit } from '@/lib/types';
import { cn } from '@/lib/utils';

const SWIPE_DISTANCE = 60;

const NAV_BUTTON =
  'inline-flex h-12 w-12 shrink-0 items-center justify-center rounded-md border border-input bg-background active:bg-accent disabled:opacity-30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

interface KioskViewerProps {
  outfit: Outfit;
  /** The picture the outfit opens on. */
  initialView: OutfitView;
  /** The button for the outfit, above its garments. */
  action: ReactNode;
  /** Undefined at either end of the results. */
  onPrevious?: () => void;
  onNext?: () => void;
  onClose: () => void;
}

/** One outfit over the whole screen; a swipe or the arrows move through the results. */
export function KioskViewer({
  outfit,
  initialView,
  action,
  onPrevious,
  onNext,
  onClose,
}: KioskViewerProps) {
  const t = useTranslations('kiosk');
  const title = useOutfitTitle()(outfit);
  const occasionLabel = useOccasionLabel();
  const touchStart = useRef<{ x: number; y: number } | null>(null);

  const handleTouchEnd = (e: React.TouchEvent) => {
    const start = touchStart.current;
    touchStart.current = null;
    if (!start) return;
    const dx = e.changedTouches[0].clientX - start.x;
    const dy = e.changedTouches[0].clientY - start.y;
    // Mostly vertical movement is someone scrolling the garments.
    if (Math.abs(dx) < SWIPE_DISTANCE || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    if (dx < 0) onNext?.();
    else onPrevious?.();
  };

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => !open && onClose()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          aria-describedby={undefined}
          className="fixed inset-0 z-50 flex flex-col bg-background focus:outline-none"
          onTouchStart={(e) => {
            touchStart.current =
              e.touches.length === 1
                ? { x: e.touches[0].clientX, y: e.touches[0].clientY }
                : null;
          }}
          onTouchEnd={handleTouchEnd}
          onKeyDown={(e) => {
            if (e.key === 'ArrowRight') onNext?.();
            if (e.key === 'ArrowLeft') onPrevious?.();
          }}
        >
          <header className="flex items-center gap-3 border-b px-6 py-4">
            <div className="min-w-0 flex-1">
              <DialogPrimitive.Title className="truncate text-2xl font-bold tracking-tight">
                {title}
              </DialogPrimitive.Title>
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <Badge variant="outline">{occasionLabel(outfit.occasion)}</Badge>
                <OutfitSeasons seasons={outfit.seasons} />
              </div>
            </div>
            <button
              type="button"
              className={NAV_BUTTON}
              onClick={onPrevious}
              disabled={!onPrevious}
              aria-label={t('previous')}
            >
              <ChevronLeft className="h-6 w-6" />
            </button>
            <button
              type="button"
              className={NAV_BUTTON}
              onClick={onNext}
              disabled={!onNext}
              aria-label={t('next')}
            >
              <ChevronRight className="h-6 w-6" />
            </button>
            <button type="button" className={NAV_BUTTON} onClick={onClose} aria-label={t('close')}>
              <X className="h-6 w-6" />
            </button>
          </header>
          {/* Keyed so that the next outfit starts on its board, scrolled to the top. */}
          <OutfitBody key={outfit.id} outfit={outfit} title={title} initialView={initialView} action={action} />
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

interface OutfitBodyProps {
  outfit: Outfit;
  title: string;
  initialView: OutfitView;
  action: ReactNode;
}

function OutfitBody({ outfit, title, initialView, action }: OutfitBodyProps) {
  const t = useTranslations('kiosk');
  const typeLabel = useTypeLabel();
  const [view, setView] = useState(initialView);

  const pictures = outfitPictures(outfit);
  // A photo removed elsewhere while it is on screen falls back to the board.
  const shown = pictures.find((picture) => picture.view === view) ?? pictures[0];

  return (
    <div className="flex min-h-0 flex-1 flex-col landscape:flex-row">
      <div className="flex min-h-0 flex-[3] flex-col bg-white">
        <div className="flex min-h-0 flex-1 items-center justify-center p-4">
          {shown.photo ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={shown.photo}
              alt={t(`photoAlt.${shown.view as 'look' | 'worn'}`, { title })}
              className="max-h-full max-w-full object-contain"
            />
          ) : (
            <KioskBoard outfit={outfit} title={title} />
          )}
        </div>
        {pictures.length > 1 && (
          <div className="flex justify-center gap-2 pb-4" role="group" aria-label={t('views.label')}>
            {pictures.map(({ view: v }) => (
              <button
                key={v}
                type="button"
                onClick={() => setView(v)}
                aria-pressed={shown.view === v}
                className={cn(
                  'h-11 rounded-full border-2 px-4 text-sm font-medium',
                  shown.view === v
                    ? 'border-zinc-900 bg-zinc-100 text-zinc-900'
                    : 'border-zinc-200 bg-white text-zinc-700'
                )}
              >
                {t(`views.${v}`)}
              </button>
            ))}
          </div>
        )}
      </div>
      <ul className="min-h-0 flex-[2] space-y-3 overflow-y-auto overscroll-contain border-t p-6 landscape:border-l landscape:border-t-0">
        <li className="flex [&>button]:flex-1">{action}</li>
        {outfit.items.map((item) => {
          const photo = item.thumbnail_url ?? item.medium_url ?? item.image_url;
          return (
            <li key={item.id} className="flex items-center gap-4 rounded-lg border bg-card p-3">
              <span className="flex h-20 w-20 shrink-0 items-center justify-center overflow-hidden rounded-md bg-white">
                {photo ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={photo} alt="" className="h-full w-full object-contain" />
                ) : (
                  <Shirt className="h-8 w-8 text-zinc-300" aria-hidden="true" />
                )}
              </span>
              <span className="min-w-0">
                <span className="block font-medium leading-snug">
                  {item.name || typeLabel(item.type)}
                </span>
                {item.name && (
                  <span className="block text-sm text-muted-foreground">{typeLabel(item.type)}</span>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
