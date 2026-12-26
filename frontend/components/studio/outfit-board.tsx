'use client';

import { useEffect, useRef, useState } from 'react';
import type Konva from 'konva';
import { Image as KonvaImage, Layer, Rect, Stage, Transformer } from 'react-konva';

import {
  clamp,
  fitOnBoard,
  garmentSize,
  MAX_PLACEMENT_WIDTH,
  MIN_PLACEMENT_WIDTH,
  type BoardLayout,
  type BoardPlacement,
} from '@/lib/studio/board-layout';
import { loadCutout, photoBackground, type PhotoBackground } from '@/lib/studio/cutout';
import type { StudioItem } from '@/lib/studio/editor-state';
import { nameTile } from '@/lib/studio/name-tile';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';

const BOARD_COLOR = '#ffffff';

export interface OutfitBoardProps {
  items: StudioItem[];
  layout: BoardLayout;
  width: number;
  height: number;
  selectedId: string | null;
  onSelect: (itemId: string | null) => void;
  onPlace: (itemId: string, placement: Partial<Omit<BoardPlacement, 'z'>>) => void;
  /** Garments placed automatically, to be moved wholly onto the board once their photo is known. */
  unfitted?: string[];
  onFit?: (itemId: string, placement: Pick<BoardPlacement, 'cx' | 'cy'>) => void;
  /** Told, once a garment's photo is ready, what became of its background. */
  onCutout?: (itemId: string, background: PhotoBackground) => void;
}

export function boardImageUrl(item: StudioItem): string | null {
  return item.medium_url || item.image_url || item.thumbnail_url || null;
}

/**
 * The garment photo with its background cleared, so it covers what lies behind it, or a tile
 * with the garment's name when there is no photo to show.
 */
function useCutout(src: string | null, name: string): HTMLCanvasElement | HTMLImageElement | null {
  const [image, setImage] = useState<HTMLCanvasElement | HTMLImageElement | null>(null);
  useEffect(() => {
    setImage(null);
    if (!src) {
      setImage(nameTile(name));
      return;
    }
    let cancelled = false;
    loadCutout(src).then(
      (img) => {
        if (!cancelled) setImage(img);
      },
      () => {
        if (!cancelled) setImage(nameTile(name));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [src, name]);
  return image;
}

function naturalSize(image: HTMLCanvasElement | HTMLImageElement): [number, number] {
  return image instanceof HTMLImageElement
    ? [image.naturalWidth, image.naturalHeight]
    : [image.width, image.height];
}

interface GarmentProps {
  item: StudioItem;
  placement: BoardPlacement;
  boardWidth: number;
  boardHeight: number;
  register: (itemId: string, node: Konva.Image | null) => void;
  onSelect: (itemId: string) => void;
  onPlace: OutfitBoardProps['onPlace'];
  onCutout?: OutfitBoardProps['onCutout'];
  fit: boolean;
  onFit?: OutfitBoardProps['onFit'];
}

function Garment({
  item,
  placement,
  boardWidth,
  boardHeight,
  register,
  onSelect,
  onPlace,
  onCutout,
  fit,
  onFit,
}: GarmentProps) {
  const typeLabel = useTypeLabel();
  const image = useCutout(boardImageUrl(item), item.name || typeLabel(item.type));
  const reportCutout = useRef(onCutout);
  reportCutout.current = onCutout;
  useEffect(() => {
    if (image) reportCutout.current?.(item.id, photoBackground(image));
  }, [image, item.id]);
  const [photoWidth, photoHeight] = image ? naturalSize(image) : [0, 0];
  const reportFit = useRef(onFit);
  reportFit.current = onFit;
  useEffect(() => {
    if (fit && photoWidth > 0) {
      reportFit.current?.(item.id, fitOnBoard(placement, photoHeight / photoWidth));
    }
  }, [fit, photoWidth, photoHeight, placement, item.id]);
  const { width, height } = garmentSize(placement.w, boardWidth, photoWidth, photoHeight);
  const node = useRef<Konva.Image | null>(null);

  // Only the garment itself, not the transparent margin around it, answers clicks and drags,
  // so a garment behind another can be picked wherever it shows.
  useEffect(() => {
    const garment = node.current;
    if (!garment || !image) return;
    try {
      garment.cache({ pixelRatio: window.devicePixelRatio || 1 });
      garment.drawHitFromCache();
    } catch {
      // A photo the page may not read (another origin) keeps its whole rectangle as hit area.
      garment.clearCache();
    }
    garment.getLayer()?.batchDraw();
    return () => {
      garment.clearCache();
    };
  }, [image, width, height]);

  const setCursor = (event: Konva.KonvaEventObject<MouseEvent>, cursor: string) => {
    const container = event.target.getStage()?.container();
    if (container) container.style.cursor = cursor;
  };

  return (
    <KonvaImage
      ref={(garment) => {
        node.current = garment;
        register(item.id, garment);
      }}
      image={image ?? undefined}
      // Until the photo arrives, a light square keeps the garment visible and movable.
      fill={image ? undefined : '#eeeeee'}
      x={placement.cx * boardWidth}
      y={placement.cy * boardHeight}
      width={width}
      height={height}
      offsetX={width / 2}
      offsetY={height / 2}
      draggable
      dragBoundFunc={(pos) => ({
        x: clamp(pos.x, 0, boardWidth),
        y: clamp(pos.y, 0, boardHeight),
      })}
      onMouseDown={() => onSelect(item.id)}
      onTouchStart={() => onSelect(item.id)}
      onDragStart={() => onSelect(item.id)}
      onMouseEnter={(e) => setCursor(e, 'move')}
      onMouseLeave={(e) => setCursor(e, 'default')}
      onDragEnd={(e) => {
        onPlace(item.id, {
          cx: e.target.x() / boardWidth,
          cy: e.target.y() / boardHeight,
        });
      }}
      onTransformEnd={(e) => {
        const node = e.target;
        const scale = node.scaleX();
        node.scaleX(1);
        node.scaleY(1);
        onPlace(item.id, {
          cx: node.x() / boardWidth,
          cy: node.y() / boardHeight,
          w: (node.width() * scale) / boardWidth,
        });
      }}
    />
  );
}

export function OutfitBoard({
  items,
  layout,
  width,
  height,
  selectedId,
  onSelect,
  onPlace,
  onCutout,
  unfitted = [],
  onFit,
}: OutfitBoardProps) {
  const nodes = useRef(new Map<string, Konva.Image>());
  const transformer = useRef<Konva.Transformer>(null);

  const register = (itemId: string, node: Konva.Image | null) => {
    if (node) nodes.current.set(itemId, node);
    else nodes.current.delete(itemId);
  };

  useEffect(() => {
    const tr = transformer.current;
    if (!tr) return;
    const node = selectedId ? nodes.current.get(selectedId) : undefined;
    tr.nodes(node ? [node] : []);
    tr.getLayer()?.batchDraw();
  }, [selectedId, items, layout, width]);

  const stacked = items
    .filter((item) => layout[item.id])
    .sort((a, b) => layout[a.id].z - layout[b.id].z);

  const deselectOnEmpty = (e: Konva.KonvaEventObject<MouseEvent | TouchEvent>) => {
    const target = e.target;
    if (target === target.getStage() || target.name() === 'board') onSelect(null);
  };

  return (
    <Stage
      width={width}
      height={height}
      onMouseDown={deselectOnEmpty}
      onTouchStart={deselectOnEmpty}
    >
      <Layer>
        <Rect
          name="board"
          x={0}
          y={0}
          width={width}
          height={height}
          fill={BOARD_COLOR}
          // Konva cancels touches by default, which would stop a swipe here from scrolling the page.
          preventDefault={false}
        />
        {stacked.map((item) => (
          <Garment
            key={item.id}
            item={item}
            placement={layout[item.id]}
            boardWidth={width}
            boardHeight={height}
            register={register}
            onSelect={onSelect}
            onPlace={onPlace}
            onCutout={onCutout}
            fit={unfitted.includes(item.id)}
            onFit={onFit}
          />
        ))}
      </Layer>
      <Layer>
        <Transformer
          ref={transformer}
          rotateEnabled={false}
          flipEnabled={false}
          keepRatio
          enabledAnchors={['top-left', 'top-right', 'bottom-left', 'bottom-right']}
          borderStroke="#6b6b6b"
          borderDash={[4, 4]}
          anchorStroke="#6b6b6b"
          anchorFill="#ffffff"
          anchorSize={10}
          anchorCornerRadius={2}
          padding={4}
          boundBoxFunc={(oldBox, newBox) => {
            const min = MIN_PLACEMENT_WIDTH * width;
            const max = MAX_PLACEMENT_WIDTH * width;
            return newBox.width < min || newBox.width > max ? oldBox : newBox;
          }}
        />
      </Layer>
    </Stage>
  );
}
