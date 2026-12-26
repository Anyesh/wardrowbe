'use client';

import { useEffect, useMemo, useRef, useState } from 'react';

import {
  BOARD_ASPECT,
  fitOnBoard,
  garmentSize,
  layoutFromOutfitItems,
  syncLayout,
  type BoardPlacement,
} from '@/lib/studio/board-layout';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';
import { loadCutout } from '@/lib/studio/cutout';
import { nameTile } from '@/lib/studio/name-tile';
import { cn } from '@/lib/utils';

export interface BoardPreviewItem {
  id: string;
  type: string;
  name?: string | null;
  board?: BoardPlacement | null;
  image_url?: string | null;
  medium_url?: string | null;
  thumbnail_url?: string | null;
}

interface BoardPreviewProps {
  items: BoardPreviewItem[];
  /** Spoken name of the picture, e.g. the outfit title. */
  label: string;
  /** Cards pass 'thumbnail' to load small photos; the detail page the medium ones. */
  quality?: 'thumbnail' | 'medium';
  className?: string;
}

type Cutout = HTMLCanvasElement | HTMLImageElement;

function photoUrl(item: BoardPreviewItem, quality: 'thumbnail' | 'medium'): string | null {
  return quality === 'thumbnail'
    ? item.thumbnail_url || item.medium_url || item.image_url || null
    : item.medium_url || item.image_url || item.thumbnail_url || null;
}

function naturalSize(image: Cutout): [number, number] {
  return image instanceof HTMLImageElement
    ? [image.naturalWidth, image.naturalHeight]
    : [image.width, image.height];
}

/**
 * An outfit laid out as on the Studio board, drawn once on a plain canvas: no dragging,
 * and light enough for a grid of cards. Outfits saved before the board existed are laid
 * out automatically, like in the Studio.
 */
export function BoardPreview({ items, label, quality = 'medium', className }: BoardPreviewProps) {
  const typeLabel = useTypeLabel();
  const frame = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(0);
  const [visible, setVisible] = useState(false);
  const [cutouts, setCutouts] = useState<Record<string, Cutout>>({});

  const saved = useMemo(() => layoutFromOutfitItems(items), [items]);
  const layout = useMemo(() => syncLayout(items, saved), [items, saved]);
  const photos = useMemo(
    () =>
      items.map((item) => ({
        id: item.id,
        url: photoUrl(item, quality),
        name: item.name || typeLabel(item.type),
      })),
    [items, quality, typeLabel]
  );

  useEffect(() => {
    const el = frame.current;
    if (!el) return;
    if (typeof ResizeObserver === 'undefined') {
      setWidth(el.clientWidth);
      return;
    }
    const resize = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    resize.observe(el);
    return () => resize.disconnect();
  }, []);

  // Photos load only once the board scrolls into view, so a long lookbook stays quick.
  useEffect(() => {
    const el = frame.current;
    if (!el) return;
    if (typeof IntersectionObserver === 'undefined') {
      setVisible(true);
      return;
    }
    const seen = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setVisible(true);
          seen.disconnect();
        }
      },
      { rootMargin: '200px' }
    );
    seen.observe(el);
    return () => seen.disconnect();
  }, []);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    for (const { id, url, name } of photos) {
      const show = (image: Cutout) => {
        if (!cancelled) setCutouts((prev) => (prev[id] === image ? prev : { ...prev, [id]: image }));
      };
      if (url) loadCutout(url).then(show, () => show(nameTile(name)));
      else show(nameTile(name));
    }
    return () => {
      cancelled = true;
    };
  }, [photos, visible]);

  useEffect(() => {
    const el = canvas.current;
    if (!el || width === 0) return;
    const height = width / BOARD_ASPECT;
    const ratio = window.devicePixelRatio || 1;
    el.width = Math.round(width * ratio);
    el.height = Math.round(height * ratio);
    const ctx = el.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, width, height);
    ctx.imageSmoothingQuality = 'high';
    const stacked = Object.keys(layout).sort((a, b) => layout[a].z - layout[b].z);
    for (const id of stacked) {
      const image = cutouts[id];
      if (!image) continue;
      const [photoWidth, photoHeight] = naturalSize(image);
      // A garment laid out automatically is kept wholly on the board, as in the Studio.
      const { cx, cy } =
        saved[id] || photoWidth === 0 ? layout[id] : fitOnBoard(layout[id], photoHeight / photoWidth);
      const size = garmentSize(layout[id].w, width, photoWidth, photoHeight);
      ctx.drawImage(
        image,
        cx * width - size.width / 2,
        cy * height - size.height / 2,
        size.width,
        size.height
      );
    }
  }, [cutouts, layout, saved, width]);

  return (
    <div
      ref={frame}
      className={cn('relative w-full overflow-hidden bg-white', className)}
      style={{ aspectRatio: `${BOARD_ASPECT}` }}
    >
      <canvas
        ref={canvas}
        role="img"
        aria-label={label}
        className="absolute inset-0 h-full w-full"
      />
    </div>
  );
}
