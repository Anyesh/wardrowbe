'use client';

import { useEffect, useRef, useState } from 'react';
import type Konva from 'konva';
import { Image as KonvaImage, Layer, Rect, Stage, Transformer } from 'react-konva';

import {
  clamp,
  garmentSize,
  MAX_PLACEMENT_WIDTH,
  MIN_PLACEMENT_WIDTH,
  type BoardLayout,
  type BoardPlacement,
} from '@/lib/studio/board-layout';
import type { StudioItem } from '@/lib/studio/editor-state';

// Pure white, so that with the multiply blend the white left around a garment by
// background removal disappears into the board.
const BOARD_COLOR = '#ffffff';

export interface OutfitBoardProps {
  items: StudioItem[];
  layout: BoardLayout;
  width: number;
  height: number;
  selectedId: string | null;
  onSelect: (itemId: string | null) => void;
  onPlace: (itemId: string, placement: Partial<Omit<BoardPlacement, 'z'>>) => void;
}

export function boardImageUrl(item: StudioItem): string | null {
  return item.medium_url || item.image_url || item.thumbnail_url || null;
}

function useHtmlImage(src: string | null): HTMLImageElement | null {
  const [image, setImage] = useState<HTMLImageElement | null>(null);
  useEffect(() => {
    setImage(null);
    if (!src) return;
    const img = new window.Image();
    let cancelled = false;
    img.onload = () => {
      if (!cancelled) setImage(img);
    };
    img.src = src;
    return () => {
      cancelled = true;
      img.onload = null;
    };
  }, [src]);
  return image;
}

interface GarmentProps {
  item: StudioItem;
  placement: BoardPlacement;
  boardWidth: number;
  boardHeight: number;
  register: (itemId: string, node: Konva.Image | null) => void;
  onSelect: (itemId: string) => void;
  onPlace: OutfitBoardProps['onPlace'];
}

function Garment({
  item,
  placement,
  boardWidth,
  boardHeight,
  register,
  onSelect,
  onPlace,
}: GarmentProps) {
  const image = useHtmlImage(boardImageUrl(item));
  const { width, height } = garmentSize(
    placement.w,
    boardWidth,
    image?.naturalWidth ?? 0,
    image?.naturalHeight ?? 0
  );

  const setCursor = (event: Konva.KonvaEventObject<MouseEvent>, cursor: string) => {
    const container = event.target.getStage()?.container();
    if (container) container.style.cursor = cursor;
  };

  return (
    <KonvaImage
      ref={(node) => register(item.id, node)}
      image={image ?? undefined}
      // Until the photo arrives, a light square keeps the garment visible and movable.
      fill={image ? undefined : '#eeeeee'}
      x={placement.cx * boardWidth}
      y={placement.cy * boardHeight}
      width={width}
      height={height}
      offsetX={width / 2}
      offsetY={height / 2}
      globalCompositeOperation="multiply"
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
        <Rect name="board" x={0} y={0} width={width} height={height} fill={BOARD_COLOR} />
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
