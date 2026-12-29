'use client';

import { useEffect, useRef, useState, type MouseEvent } from 'react';
import { ImagePlus, RefreshCw, Trash2, X } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { Button } from '@/components/ui/button';
import { ACCEPTED_IMAGE_INPUT } from '@/lib/image-types';
import type { BoardPoint } from '@/lib/studio/editor-state';
import { cn } from '@/lib/utils';

export interface PhotoPin {
  itemId: string;
  at: BoardPoint;
  name: string;
  thumbnailUrl: string | null;
}

interface PhotoPanelProps {
  /** The photo shown: the one just chosen, or the outfit's saved one. */
  photoUrl: string | null;
  onChoose: (file: File) => void;
  onRemove: () => void;
  /** The spot tapped in the photo whose garment is still to be picked. */
  point: BoardPoint | null;
  onPoint: (point: BoardPoint | null) => void;
  /** Garments put on the board from a spot in the photo. */
  pins: PhotoPin[];
}

/**
 * A photo of the outfit kept beside the board. Tapping a garment in it picks that spot,
 * and the next garment chosen from the wardrobe goes to the same spot on the board.
 */
export function PhotoPanel({ photoUrl, onChoose, onRemove, point, onPoint, pins }: PhotoPanelProps) {
  const t = useTranslations('outfits.photo');
  const input = useRef<HTMLInputElement>(null);
  const [broken, setBroken] = useState(false);

  useEffect(() => setBroken(false), [photoUrl]);

  const choose = () => input.current?.click();

  const fileInput = (
    <input
      ref={input}
      type="file"
      accept={ACCEPTED_IMAGE_INPUT}
      className="hidden"
      data-testid="outfit-photo-input"
      onChange={(e) => {
        const file = e.target.files?.[0];
        if (file) onChoose(file);
        e.target.value = '';
      }}
    />
  );

  if (!photoUrl) {
    return (
      <>
        {fileInput}
        <button
          type="button"
          onClick={choose}
          className="flex w-full flex-col items-center gap-1 rounded-lg border border-dashed px-4 py-6 text-center text-sm hover:bg-muted/50"
        >
          <ImagePlus className="h-5 w-5 text-muted-foreground" />
          <span className="font-medium">{t('add')}</span>
          <span className="text-xs text-muted-foreground">{t('addHint')}</span>
        </button>
      </>
    );
  }

  const pick = (e: MouseEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    if (box.width === 0 || box.height === 0) return;
    const clamp = (v: number) => Math.min(1, Math.max(0, v));
    onPoint({
      cx: clamp((e.clientX - box.left) / box.width),
      cy: clamp((e.clientY - box.top) / box.height),
    });
  };

  return (
    <div className="space-y-2">
      {fileInput}
      <div className="flex justify-center rounded-lg border bg-muted p-2">
        {broken ? (
          <p className="px-4 py-8 text-center text-sm text-muted-foreground">
            {t('cannotPreview')}
          </p>
        ) : (
          <div
            className="relative inline-block max-w-full cursor-crosshair select-none"
            onClick={pick}
            data-testid="outfit-photo"
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={photoUrl}
              alt={t('alt')}
              draggable={false}
              onError={() => setBroken(true)}
              className="block max-h-[45vh] w-auto max-w-full"
            />
            {pins.map((pin) => (
              <span
                key={pin.itemId}
                role="img"
                aria-label={t('pinLabel', { name: pin.name })}
                className="pointer-events-none absolute h-8 w-8 -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-full border-2 border-background bg-background shadow"
                style={{ left: `${pin.at.cx * 100}%`, top: `${pin.at.cy * 100}%` }}
              >
                {pin.thumbnailUrl && (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={pin.thumbnailUrl} alt="" className="h-full w-full object-contain" />
                )}
              </span>
            ))}
            {point && (
              // White around the dot keeps it visible on a dark garment as well as a light one.
              <span
                role="img"
                aria-label={t('pointLabel')}
                className="pointer-events-none absolute -translate-x-1/2 -translate-y-1/2"
                style={{ left: `${point.cx * 100}%`, top: `${point.cy * 100}%` }}
              >
                <span className="absolute inset-0 rounded-full bg-white/80 animate-ping" />
                <span className="relative block h-5 w-5 rounded-full border-[3px] border-white bg-primary shadow-md" />
              </span>
            )}
          </div>
        )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p
          className={cn('text-xs', point ? 'font-medium text-primary' : 'text-muted-foreground')}
          aria-live="polite"
        >
          {point ? t('pickNow') : t('hint')}
        </p>
        <div className="flex gap-1">
          {point && (
            <Button size="sm" variant="ghost" onClick={() => onPoint(null)}>
              <X className="mr-1 h-4 w-4" />
              {t('cancelPoint')}
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={choose}>
            <RefreshCw className="mr-1 h-4 w-4" />
            {t('change')}
          </Button>
          <Button size="sm" variant="ghost" onClick={onRemove}>
            <Trash2 className="mr-1 h-4 w-4" />
            {t('remove')}
          </Button>
        </div>
      </div>
    </div>
  );
}
