'use client';

import { useRef, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { KioskBoard } from '@/components/kiosk/kiosk-board';
import { outfitPictures, type OutfitView } from '@/lib/outfits/kiosk-views';
import type { Outfit } from '@/lib/types';

export const ICON_BUTTON =
  'inline-flex h-12 w-12 shrink-0 items-center justify-center rounded-md active:bg-accent disabled:opacity-25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

interface KioskGalleryProps {
  outfit: Outfit;
  title: string;
  onOpen: (view: OutfitView) => void;
}

/** The outfit's board and photos side by side, one at a time, moved with the arrows or a swipe. */
export function KioskGallery({ outfit, title, onOpen }: KioskGalleryProps) {
  const t = useTranslations('kiosk');
  const strip = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState(0);
  const pictures = outfitPictures(outfit);
  const several = pictures.length > 1;

  const step = (delta: number) => {
    const el = strip.current;
    const next = (shown + delta + pictures.length) % pictures.length;
    el?.scrollTo({ left: next * el.clientWidth, behavior: 'smooth' });
  };

  return (
    <div className="flex min-h-0 w-full flex-1 flex-col rounded-lg border bg-card p-2 text-card-foreground shadow-sm">
      <div className="flex min-h-0 flex-1 items-center">
        {several && (
          <button
            type="button"
            onClick={() => step(-1)}
            aria-label={t('previousPicture')}
            className={ICON_BUTTON}
          >
            <ChevronLeft className="h-6 w-6" />
          </button>
        )}
        <div
          ref={strip}
          onScroll={(e) => {
            const { scrollLeft, clientWidth } = e.currentTarget;
            if (clientWidth > 0) setShown(Math.round(scrollLeft / clientWidth));
          }}
          className="flex h-full min-w-0 flex-1 snap-x snap-mandatory overflow-x-auto overscroll-x-contain rounded-md bg-white [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
        >
          {pictures.map(({ view, photo }) => (
            <button
              key={view}
              type="button"
              onClick={() => onOpen(view)}
              aria-label={t('open', { title })}
              className="flex h-full w-full shrink-0 snap-center snap-always items-center justify-center p-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
            >
              {photo ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={photo}
                  alt={t(`photoAlt.${view as 'look' | 'worn'}`, { title })}
                  draggable={false}
                  className="max-h-full max-w-full rounded-md object-contain"
                />
              ) : (
                <KioskBoard outfit={outfit} title={title} />
              )}
            </button>
          ))}
        </div>
        {several && (
          <button
            type="button"
            onClick={() => step(1)}
            aria-label={t('nextPicture')}
            className={ICON_BUTTON}
          >
            <ChevronRight className="h-6 w-6" />
          </button>
        )}
      </div>
      {several && (
        <div className="flex items-center justify-between gap-2 px-3 pb-1 pt-1 text-sm text-muted-foreground">
          <span className="truncate">{t(`views.${pictures[shown]?.view ?? 'board'}`)}</span>
          <span className="shrink-0 tabular-nums">{`${shown + 1} / ${pictures.length}`}</span>
        </div>
      )}
    </div>
  );
}
