import { describe, it, expect, vi, beforeEach } from 'vitest';

import { canonicalItemOrder, ITEM_ROLE, slotsForType } from '@/lib/studio/canonical-order';
import { computeWarnings } from '@/lib/studio/warnings';
import {
  studioReducer,
  INITIAL_STUDIO_STATE,
  type StudioItem,
  type StudioEditorState,
} from '@/lib/studio/editor-state';
import { mergeAiAssist } from '@/lib/studio/ai-assist-merge';
import { saveDraft, loadDraft, clearDraft } from '@/lib/studio/draft-storage';
import { computeEditLoadPhase } from '@/lib/studio/edit-load';

function makeItem(id: string, type: string): StudioItem {
  return { id, type, name: `${type} item`, thumbnail_url: null, image_url: null, primary_color: null };
}

describe('canonicalItemOrder', () => {
  it('sorts items by role hierarchy', () => {
    const items = [
      makeItem('1', 'sneakers'),
      makeItem('2', 'jeans'),
      makeItem('3', 't-shirt'),
    ];
    const sorted = canonicalItemOrder(items);
    expect(sorted.map((i) => i.type)).toEqual(['t-shirt', 'jeans', 'sneakers']);
  });

  it('puts full_body before base_top', () => {
    const items = [makeItem('1', 'shirt'), makeItem('2', 'dress')];
    const sorted = canonicalItemOrder(items);
    expect(sorted[0].type).toBe('dress');
  });

  it('preserves original order within the same role', () => {
    const items = [makeItem('a', 'hat'), makeItem('b', 'scarf'), makeItem('c', 'belt')];
    const sorted = canonicalItemOrder(items);
    expect(sorted.map((i) => i.id)).toEqual(['a', 'b', 'c']);
  });

  it('puts a tee before the sweater worn over it', () => {
    const items = [makeItem('1', 'sweater'), makeItem('2', 'jeans'), makeItem('3', 't-shirt')];
    expect(canonicalItemOrder(items).map((i) => i.id)).toEqual(['3', '1', '2']);
  });

  it('handles empty list', () => {
    expect(canonicalItemOrder([])).toEqual([]);
  });

  it('puts unknown types at the end', () => {
    const items = [makeItem('1', 'unknown-thing'), makeItem('2', 'shirt')];
    const sorted = canonicalItemOrder(items);
    expect(sorted[0].type).toBe('shirt');
    expect(sorted[1].type).toBe('unknown-thing');
  });

  it('ITEM_ROLE covers core wardrobe types', () => {
    const coreTypes = ['shirt', 't-shirt', 'pants', 'jeans', 'dress', 'shoes', 'sneakers', 'jacket'];
    for (const t of coreTypes) {
      expect(ITEM_ROLE[t]).toBeDefined();
    }
  });

  it('gives tights a separate slot from a skirt, dress, and socks', () => {
    expect(ITEM_ROLE.tights).toBe('legwear');
    expect(slotsForType('tights')).toEqual(['legwear']);
    for (const type of ['skirt', 'dress', 'socks']) {
      expect(slotsForType(type)).not.toContain('legwear');
    }
    const sorted = canonicalItemOrder([
      makeItem('1', 'socks'),
      makeItem('2', 'tights'),
      makeItem('3', 'skirt'),
    ]);
    expect(sorted.map((item) => item.type)).toEqual(['skirt', 'tights', 'socks']);
  });

  it('does not count tights as a bottom or a second bottom', () => {
    const t = (key: string) => key;
    expect(computeWarnings([makeItem('1', 'shirt'), makeItem('2', 'tights')], t))
      .toContain('warnings.noBottoms');
    expect(computeWarnings([makeItem('1', 'skirt'), makeItem('2', 'tights')], t))
      .not.toContain('warnings.multipleBottoms');
  });
});

describe('studioReducer', () => {
  it('adds an item', () => {
    const item = makeItem('1', 'shirt');
    const state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item });
    expect(state.items).toHaveLength(1);
    expect(state.isDirty).toBe(true);
  });

  it('does not add duplicate item', () => {
    const item = makeItem('1', 'shirt');
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item });
    state = studioReducer(state, { type: 'ADD_ITEM', item });
    expect(state.items).toHaveLength(1);
  });

  it('removes an item', () => {
    const item = makeItem('1', 'shirt');
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'ADD_ITEM', item });
    state = studioReducer(state, { type: 'REMOVE_ITEM', itemId: '1' });
    expect(state.items).toHaveLength(0);
  });

  it('toggling adds then removes', () => {
    const item = makeItem('1', 'shirt');
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'TOGGLE_ITEM', item });
    expect(state.items).toHaveLength(1);
    state = studioReducer(state, { type: 'TOGGLE_ITEM', item });
    expect(state.items).toHaveLength(0);
  });

  it('sets name', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, { type: 'SET_NAME', name: 'My look' });
    expect(state.name).toBe('My look');
    expect(state.isDirty).toBe(true);
  });

  it('sets occasion', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, { type: 'SET_OCCASION', occasion: 'casual' });
    expect(state.occasion).toBe('casual');
  });

  it('replaces canvas', () => {
    const items = [makeItem('1', 'shirt'), makeItem('2', 'jeans')];
    const state = studioReducer(INITIAL_STUDIO_STATE, { type: 'REPLACE_CANVAS', items });
    expect(state.items).toHaveLength(2);
  });

  it('loads state without marking dirty', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, {
      type: 'LOAD',
      state: { name: 'Loaded', occasion: 'formal' },
    });
    expect(state.name).toBe('Loaded');
    expect(state.occasion).toBe('formal');
    expect(state.isDirty).toBe(false);
  });

  it('resets to initial state', () => {
    let state = studioReducer(INITIAL_STUDIO_STATE, { type: 'SET_NAME', name: 'test' });
    state = studioReducer(state, { type: 'RESET' });
    expect(state.name).toBe('');
    expect(state.items).toHaveLength(0);
    expect(state.isDirty).toBe(false);
  });

  it('no-ops on SET_NAME with same value', () => {
    const state: StudioEditorState = { ...INITIAL_STUDIO_STATE, name: 'same' };
    const next = studioReducer(state, { type: 'SET_NAME', name: 'same' });
    expect(next).toBe(state);
  });

  it('no-ops on REMOVE_ITEM with non-existent id', () => {
    const state = studioReducer(INITIAL_STUDIO_STATE, { type: 'REMOVE_ITEM', itemId: 'nope' });
    expect(state).toBe(INITIAL_STUDIO_STATE);
  });
});

describe('mergeAiAssist', () => {
  it('adds tights to an outfit with a skirt and socks', () => {
    const canvas = [makeItem('1', 'skirt'), makeItem('2', 'socks')];
    const { merged, skipped } = mergeAiAssist(canvas, [makeItem('3', 'tights')]);
    expect(merged.map((item) => item.type)).toEqual(['skirt', 'tights', 'socks']);
    expect(skipped).toHaveLength(0);
  });

  it('adds AI items that fill empty roles', () => {
    const canvas = [makeItem('1', 'shirt')];
    const aiItems = [makeItem('2', 'jeans'), makeItem('3', 'sneakers')];
    const { merged, skipped } = mergeAiAssist(canvas, aiItems);
    expect(merged).toHaveLength(3);
    expect(skipped).toHaveLength(0);
  });

  it('skips AI items that conflict with existing roles', () => {
    const canvas = [makeItem('1', 'shirt')];
    const aiItems = [makeItem('2', 't-shirt'), makeItem('3', 'jeans')];
    const { merged, skipped } = mergeAiAssist(canvas, aiItems);
    expect(merged).toHaveLength(2);
    expect(skipped).toHaveLength(1);
    expect(skipped[0].item.id).toBe('2');
    expect(skipped[0].conflict.id).toBe('1');
  });

  it('names an AI item merged earlier in the same call as the conflict', () => {
    const canvas = [makeItem('1', 'sneakers')];
    const aiItems = [makeItem('2', 'dress'), makeItem('3', 'shirt')];
    const { merged, skipped } = mergeAiAssist(canvas, aiItems);
    expect(merged.map((item) => item.id)).toEqual(['2', '1']);
    expect(skipped.map((s) => [s.item.id, s.conflict.id])).toEqual([['3', '2']]);
  });

  it('layers a coat or cardigan from the AI over a hoodie on the canvas', () => {
    const canvas = [makeItem('1', 'hoodie'), makeItem('2', 'jeans')];
    const aiItems = [makeItem('3', 'coat'), makeItem('4', 'cardigan')];
    const { merged, skipped } = mergeAiAssist(canvas, aiItems);
    expect(merged.map((item) => item.id).sort()).toEqual(['1', '2', '3', '4']);
    expect(skipped).toHaveLength(0);
  });

  it('skips a second hoodie from the AI', () => {
    const canvas = [makeItem('1', 'hoodie')];
    const { merged, skipped } = mergeAiAssist(canvas, [makeItem('2', 'hoodie')]);
    expect(merged.map((item) => item.id)).toEqual(['1']);
    expect(skipped.map((s) => [s.item.id, s.conflict.id])).toEqual([['2', '1']]);
  });

  it('layers a sweater from the AI over a tee on the canvas and skips a second one', () => {
    const canvas = [makeItem('1', 'sweater'), makeItem('2', 'jeans')];
    const aiItems = [makeItem('3', 't-shirt'), makeItem('4', 'sweatshirt'), makeItem('5', 'polo')];
    const { merged, skipped } = mergeAiAssist(canvas, aiItems);
    expect(merged.map((item) => item.id)).toEqual(['3', '1', '2']);
    expect(skipped.map((s) => [s.item.id, s.conflict.id])).toEqual([
      ['4', '1'],
      ['5', '3'],
    ]);
  });

  it.each([
    ['dress', 'sweater'],
    ['sweater', 'dress'],
  ])('keeps a %s on the canvas and skips a %s from the AI', (onCanvas, fromAi) => {
    const { merged, skipped } = mergeAiAssist([makeItem('1', onCanvas)], [makeItem('2', fromAi)]);
    expect(merged.map((item) => item.id)).toEqual(['1']);
    expect(skipped.map((s) => [s.item.id, s.conflict.id])).toEqual([['2', '1']]);
  });

  it('skips items already on canvas', () => {
    const canvas = [makeItem('1', 'shirt')];
    const aiItems = [makeItem('1', 'shirt')];
    const { merged } = mergeAiAssist(canvas, aiItems);
    expect(merged).toHaveLength(1);
  });

  it('allows multiple accessories', () => {
    const canvas = [makeItem('1', 'hat')];
    const aiItems = [makeItem('2', 'scarf'), makeItem('3', 'belt')];
    const { merged, skipped } = mergeAiAssist(canvas, aiItems);
    expect(merged).toHaveLength(3);
    expect(skipped).toHaveLength(0);
  });

  it('returns canonical order', () => {
    const canvas = [makeItem('1', 'sneakers')];
    const aiItems = [makeItem('2', 'shirt'), makeItem('3', 'jeans')];
    const { merged } = mergeAiAssist(canvas, aiItems);
    expect(merged[0].type).toBe('shirt');
    expect(merged[1].type).toBe('jeans');
    expect(merged[2].type).toBe('sneakers');
  });
});

describe('computeWarnings with a layer worn alone', () => {
  const t = (key: string) => key;

  it('counts a hoodie as the top', () => {
    const items = [makeItem('1', 'hoodie'), makeItem('2', 'jeans'), makeItem('3', 'sneakers')];
    expect(computeWarnings(items, t)).toEqual([]);
  });

  it('asks for bottoms when a hoodie is the only piece', () => {
    expect(computeWarnings([makeItem('1', 'hoodie')], t)).toContain('warnings.noBottoms');
  });

  it('counts a sweater worn alone or over a tee as the top', () => {
    const alone = [makeItem('1', 'sweater'), makeItem('2', 'jeans'), makeItem('3', 'sneakers')];
    expect(computeWarnings(alone, t)).toEqual([]);
    expect(computeWarnings([makeItem('4', 't-shirt'), ...alone], t)).toEqual([]);
  });

  it('still asks for a top under a coat', () => {
    expect(computeWarnings([makeItem('1', 'coat'), makeItem('2', 'jeans')], t)).toContain(
      'warnings.noTop'
    );
  });
});

describe('draft-storage', () => {
  let store: Record<string, string>;

  beforeEach(() => {
    store = {};
    const mockStorage = {
      getItem: vi.fn((key: string) => store[key] ?? null),
      setItem: vi.fn((key: string, value: string) => { store[key] = value; }),
      removeItem: vi.fn((key: string) => { delete store[key]; }),
    };
    Object.defineProperty(window, 'localStorage', { value: mockStorage, writable: true });
  });

  it('saves and loads a draft', () => {
    saveDraft({ items: ['a', 'b'], name: 'My draft', occasion: 'casual' });
    const loaded = loadDraft();
    expect(loaded).not.toBeNull();
    expect(loaded!.items).toEqual(['a', 'b']);
    expect(loaded!.name).toBe('My draft');
    expect(loaded!.occasion).toBe('casual');
  });

  it('returns null when no draft saved', () => {
    expect(loadDraft()).toBeNull();
  });

  it('clears draft', () => {
    saveDraft({ items: ['a'], name: '', occasion: null });
    clearDraft();
    expect(loadDraft()).toBeNull();
  });

  it('expired drafts return null', () => {
    saveDraft({ items: ['a'], name: '', occasion: null });
    const raw = JSON.parse(store['studio_draft_v1']);
    raw.timestamp = Date.now() - 25 * 60 * 60 * 1000;
    store['studio_draft_v1'] = JSON.stringify(raw);
    expect(loadDraft()).toBeNull();
  });
});

describe('computeEditLoadPhase', () => {
  it('returns ready when editLoaded is true', () => {
    expect(
      computeEditLoadPhase({
        isLoading: false,
        isError: false,
        errorStatus: null,
        hasData: true,
        isWorn: false,
        editLoaded: true,
      })
    ).toBe('ready');
  });

  it('returns missing on 404 error', () => {
    expect(
      computeEditLoadPhase({
        isLoading: false,
        isError: true,
        errorStatus: 404,
        hasData: false,
        isWorn: false,
        editLoaded: false,
      })
    ).toBe('missing');
  });

  it('returns error on non-404 error', () => {
    expect(
      computeEditLoadPhase({
        isLoading: false,
        isError: true,
        errorStatus: 500,
        hasData: false,
        isWorn: false,
        editLoaded: false,
      })
    ).toBe('error');
  });

  it('returns loading while fetching', () => {
    expect(
      computeEditLoadPhase({
        isLoading: true,
        isError: false,
        errorStatus: null,
        hasData: false,
        isWorn: false,
        editLoaded: false,
      })
    ).toBe('loading');
  });

  it('returns wornImmutable when data is worn', () => {
    expect(
      computeEditLoadPhase({
        isLoading: false,
        isError: false,
        errorStatus: null,
        hasData: true,
        isWorn: true,
        editLoaded: false,
      })
    ).toBe('wornImmutable');
  });
});
