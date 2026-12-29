import { describe, expect, it } from 'vitest';

import {
  autoPlacement,
  BOARD_ASPECT,
  fitOnBoard,
  garmentSize,
  isBack,
  isFront,
  layoutFromOutfitItems,
  MAX_PLACEMENT_WIDTH,
  MIN_PLACEMENT_WIDTH,
  movePlacement,
  restack,
  sanitizeLayout,
  syncLayout,
  type BoardLayout,
} from '@/lib/studio/board-layout';
import { INITIAL_STUDIO_STATE, studioReducer, type StudioItem } from '@/lib/studio/editor-state';

function item(id: string, type: string): StudioItem {
  return { id, type, name: null, thumbnail_url: null, image_url: null, primary_color: null };
}

function stackOrder(layout: BoardLayout): string[] {
  return Object.keys(layout).sort((a, b) => layout[a].z - layout[b].z);
}

describe('autoPlacement', () => {
  it('lays the outfit out top to bottom like a flat lay', () => {
    const top = autoPlacement(item('t', 't-shirt'), []);
    const trousers = autoPlacement(item('j', 'jeans'), []);
    const shoes = autoPlacement(item('s', 'sneakers'), []);
    expect(top.cy).toBeLessThan(trousers.cy);
    expect(trousers.cy).toBeLessThan(shoes.cy);
  });

  it('shifts a second garment of the same role so it does not hide the first', () => {
    const first = autoPlacement(item('a', 't-shirt'), []);
    const second = autoPlacement(item('b', 't-shirt'), [{ ...item('a', 't-shirt'), cx: first.cx }]);
    expect(second.cx).not.toBe(first.cx);
    expect(second.cy).not.toBe(first.cy);
  });
});

describe('syncLayout', () => {
  it('gives a replacement the place that came free, not the one of a garment still there', () => {
    const both = syncLayout([item('a', 't-shirt'), item('b', 't-shirt')], {});
    const next = syncLayout([item('b', 't-shirt'), item('c', 't-shirt')], both);
    expect(next.b).toMatchObject({ cx: both.b.cx, cy: both.b.cy });
    expect(next.c).toMatchObject({ cx: both.a.cx, cy: both.a.cy });
  });

  it.each([
    'dress', 't-shirt', 'blazer', 'suit', 'jacket', 'jeans', 'sneakers', 'socks', 'tie', 'bag',
  ])('never puts a replacement %s on another one, once fitted on the board', (type) => {
    const fit = (layout: BoardLayout) =>
      Object.fromEntries(
        Object.entries(layout).map(([id, place]) => [id, { ...place, ...fitOnBoard(place, 1.2) }])
      );
    const start = [item('a', type), item('b', type), item('c', type)];
    const board = fit(syncLayout(start, {}));
    for (const removed of start) {
      const left = start.filter((i) => i !== removed);
      const next = fit(syncLayout([...left, item('new', type)], board));
      for (const { id } of left) expect(Math.abs(next.new.cx - next[id].cx)).toBeGreaterThan(0.03);
    }
  });

  it('stacks new garments by role, the top above the trousers', () => {
    const layout = syncLayout([item('j', 'jeans'), item('t', 't-shirt'), item('s', 'sneakers')], {});
    expect(stackOrder(layout)).toEqual(['j', 's', 't']);
  });

  it('keeps the placement of garments already on the board and drops removed ones', () => {
    const start = syncLayout([item('t', 't-shirt'), item('j', 'jeans')], {});
    const moved = movePlacement(start, 't', { cx: 0.1, cy: 0.9, w: 0.5 });
    const next = syncLayout([item('t', 't-shirt'), item('s', 'sneakers')], moved);
    expect(Object.keys(next).sort()).toEqual(['s', 't']);
    expect(next.t).toMatchObject({ cx: 0.1, cy: 0.9, w: 0.5 });
  });

  it('slots a new top under an outer layer the user brought forward', () => {
    const start = syncLayout([item('c', 'jacket'), item('j', 'jeans')], {});
    const next = syncLayout([item('c', 'jacket'), item('j', 'jeans'), item('t', 't-shirt')], start);
    expect(stackOrder(next)).toEqual(['j', 't', 'c']);
  });
});

describe('movePlacement', () => {
  it('keeps the garment on the board and within the size limits', () => {
    const layout = syncLayout([item('t', 't-shirt')], {});
    const tooFar = movePlacement(layout, 't', { cx: -1, cy: 2, w: 9 });
    expect(tooFar.t).toMatchObject({ cx: 0, cy: 1, w: MAX_PLACEMENT_WIDTH });
    const tooSmall = movePlacement(layout, 't', { w: 0 });
    expect(tooSmall.t.w).toBe(MIN_PLACEMENT_WIDTH);
  });

  it('returns the same layout when nothing changes', () => {
    const layout = syncLayout([item('t', 't-shirt')], {});
    expect(movePlacement(layout, 't', { cx: layout.t.cx })).toBe(layout);
    expect(movePlacement(layout, 'missing', { cx: 0.2 })).toBe(layout);
  });
});

describe('restack', () => {
  it('swaps a garment with its neighbour and stops at either end', () => {
    const layout = syncLayout([item('j', 'jeans'), item('t', 't-shirt')], {});
    expect(isFront(layout, 't')).toBe(true);
    const back = restack(layout, 't', -1);
    expect(stackOrder(back)).toEqual(['t', 'j']);
    expect(isBack(back, 't')).toBe(true);
    expect(restack(back, 't', -1)).toBe(back);
  });
});

describe('sanitizeLayout', () => {
  it('keeps only well-formed placements from a stored draft', () => {
    const layout = sanitizeLayout({
      ok: { cx: 0.5, cy: 0.5, w: 0.3, z: 7 },
      bad: { cx: 'x', cy: 0.5, w: 0.3, z: 1 },
      none: null,
    });
    expect(layout).toEqual({ ok: { cx: 0.5, cy: 0.5, w: 0.3, z: 0 } });
    expect(sanitizeLayout(undefined)).toEqual({});
  });
});

describe('layoutFromOutfitItems', () => {
  it('reads the saved board and leaves out items saved before it existed', () => {
    const layout = layoutFromOutfitItems([
      { id: 't', board: { cx: 0.3, cy: 0.2, w: 0.5, z: 4 } },
      { id: 'j', board: null },
      { id: 's' },
    ]);
    expect(layout).toEqual({ t: { cx: 0.3, cy: 0.2, w: 0.5, z: 0 } });
  });
});

describe('studioReducer board actions', () => {
  it('places a garment as soon as it is added and forgets it once removed', () => {
    const added = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item: item('t', 't-shirt') });
    expect(added.layout.t).toBeDefined();
    const removed = studioReducer(added, { type: 'REMOVE_ITEM', itemId: 't' });
    expect(removed.layout).toEqual({});
  });

  it('moves, resizes and restacks a garment, marking the draft dirty', () => {
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item: item('j', 'jeans') });
    state = studioReducer(state, { type: 'ADD_ITEM', item: item('t', 't-shirt') });
    state = studioReducer({ ...state, isDirty: false }, {
      type: 'PLACE_ITEM',
      itemId: 'j',
      placement: { cx: 0.2, w: 0.6 },
    });
    expect(state.isDirty).toBe(true);
    expect(state.layout.j).toMatchObject({ cx: 0.2, w: 0.6 });
    state = studioReducer(state, { type: 'RESTACK_ITEM', itemId: 'j', direction: 1 });
    expect(stackOrder(state.layout)).toEqual(['t', 'j']);
  });

  it('lays out the items of a loaded outfit that has no saved layout', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, {
      type: 'LOAD',
      state: { items: [item('t', 't-shirt'), item('j', 'jeans')] },
    });
    expect(Object.keys(state.layout).sort()).toEqual(['j', 't']);
    expect(state.isDirty).toBe(false);
  });
});

describe('garmentSize', () => {
  it('draws the whole photo of a tall garment instead of cropping it', () => {
    // A kimono photo twice as tall as it is wide, given a quarter of a 400px board.
    expect(garmentSize(0.25, 400, 600, 1200)).toEqual({ width: 100, height: 200 });
  });

  it('keeps a wide photo wide', () => {
    expect(garmentSize(0.5, 400, 900, 300)).toEqual({ width: 200, height: 200 / 3 });
  });

  it('draws a square while the photo has no size yet', () => {
    expect(garmentSize(0.5, 400, 0, 0)).toEqual({ width: 200, height: 200 });
  });
});

describe('fitOnBoard', () => {
  it('moves a tall garment down just enough for its top to show', () => {
    // A hoodie photo 4:3 tall in the mid-layer slot would reach above the board.
    const placement = { cx: 0.64, cy: 0.24, w: 0.52 };
    const halfHeight = (0.52 * (4 / 3) * BOARD_ASPECT) / 2;
    const { cx, cy } = fitOnBoard(placement, 4 / 3);
    expect(cy - halfHeight).toBeCloseTo(0.02);
    expect(cx).toBe(0.64);
  });

  it('leaves a garment that already lies on the board where it is', () => {
    expect(fitOnBoard({ cx: 0.5, cy: 0.88, w: 0.4 }, 0.5)).toEqual({ cx: 0.5, cy: 0.88 });
  });

  it('centres a garment taller than the board and keeps it inside sideways', () => {
    const { cx, cy } = fitOnBoard({ cx: 0.2, cy: 0.3, w: 0.9 }, 2);
    expect(cy).toBe(0.5);
    expect(cx).toBeCloseTo(0.47);
  });
});

describe('studioReducer fitting', () => {
  it('fits a new garment without counting it as a change, once', () => {
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item: item('h', 'hoodie') });
    expect(state.unfitted).toEqual(['h']);
    state = studioReducer({ ...state, isDirty: false }, {
      type: 'FIT_ITEM',
      itemId: 'h',
      placement: { cx: 0.6, cy: 0.3 },
    });
    expect(state.layout.h).toMatchObject({ cx: 0.6, cy: 0.3 });
    expect(state.unfitted).toEqual([]);
    expect(state.isDirty).toBe(false);
    const again = studioReducer(state, { type: 'FIT_ITEM', itemId: 'h', placement: { cx: 0.1, cy: 0.1 } });
    expect(again).toBe(state);
  });

  it('leaves a garment moved by hand where it was put', () => {
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item: item('h', 'hoodie') });
    state = studioReducer(state, { type: 'PLACE_ITEM', itemId: 'h', placement: { cy: 0.1 } });
    expect(state.unfitted).toEqual([]);
  });

  it('fits only the garments of a loaded outfit that had no saved place', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, {
      type: 'LOAD',
      state: {
        items: [item('t', 't-shirt'), item('j', 'jeans')],
        layout: { t: { cx: 0.3, cy: 0.3, w: 0.5, z: 0 } },
      },
    });
    expect(state.unfitted).toEqual(['j']);
  });
});

describe('studioReducer spots picked in the photo', () => {
  it('puts a new garment at the spot and still keeps it wholly on the board', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, {
      type: 'ADD_ITEM',
      item: item('j', 'jeans'),
      at: { cx: 0.2, cy: 0.55 },
    });
    expect(state.layout.j).toMatchObject({ cx: 0.2, cy: 0.55 });
    expect(state.unfitted).toEqual(['j']);
    expect(state.isDirty).toBe(true);
  });

  it('moves a garment already on the board to the spot', () => {
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item: item('s', 'sneakers') });
    state = studioReducer(state, { type: 'PLACE_ITEM', itemId: 's', placement: { cx: 0.5 } });
    state = studioReducer({ ...state, isDirty: false }, {
      type: 'PIN_ITEM',
      itemId: 's',
      at: { cx: 0.7, cy: 0.8 },
    });
    expect(state.layout.s).toMatchObject({ cx: 0.7, cy: 0.8 });
    expect(state.unfitted).toEqual(['s']);
    expect(state.isDirty).toBe(true);
  });

  it('ignores a spot for a garment that is not on the board', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, {
      type: 'PIN_ITEM',
      itemId: 'x',
      at: { cx: 0.7, cy: 0.8 },
    });
    expect(state).toBe(INITIAL_STUDIO_STATE);
  });
});
