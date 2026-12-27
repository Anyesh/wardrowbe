import {
  movePlacement,
  restack,
  syncLayout,
  type BoardLayout,
  type BoardPlacement,
} from '@/lib/studio/board-layout';
import { canonicalItemOrder } from '@/lib/studio/canonical-order';
import { toggleSeason } from '@/lib/studio/seasons';

export interface StudioItem {
  id: string;
  type: string;
  name: string | null;
  thumbnail_url?: string | null;
  image_url?: string | null;
  medium_url?: string | null;
  primary_color?: string | null;
}

export interface StudioEditorState {
  items: StudioItem[];
  /** Where each garment sits on the board, keyed by item id. */
  layout: BoardLayout;
  /**
   * Garments placed automatically and not moved since: once the board knows their photo's
   * proportions it moves them, if needed, so that all of each lies on the board.
   */
  unfitted: string[];
  name: string;
  occasion: string | null;
  seasons: string[];
  isDirty: boolean;
  lastModified: number;
}

export const INITIAL_STUDIO_STATE: StudioEditorState = {
  items: [],
  layout: {},
  unfitted: [],
  name: '',
  occasion: null,
  seasons: [],
  isDirty: false,
  lastModified: 0,
};

/** A point on the board, as fractions of its width and height. */
export type BoardPoint = Pick<BoardPlacement, 'cx' | 'cy'>;

export type StudioAction =
  /** `at` centres the new garment there instead of in the slot for its role. */
  | { type: 'ADD_ITEM'; item: StudioItem; at?: BoardPoint }
  /** Centres a garment already on the board at a point, such as one picked in the photo. */
  | { type: 'PIN_ITEM'; itemId: string; at: BoardPoint }
  | { type: 'REMOVE_ITEM'; itemId: string }
  | { type: 'TOGGLE_ITEM'; item: StudioItem }
  | {
      type: 'PLACE_ITEM';
      itemId: string;
      placement: Partial<Omit<BoardPlacement, 'z'>>;
    }
  | {
      type: 'FIT_ITEM';
      itemId: string;
      placement: Pick<BoardPlacement, 'cx' | 'cy'>;
    }
  | { type: 'RESTACK_ITEM'; itemId: string; direction: 1 | -1 }
  | { type: 'SET_NAME'; name: string }
  | { type: 'SET_OCCASION'; occasion: string }
  | { type: 'TOGGLE_SEASON'; season: string }
  | { type: 'REPLACE_CANVAS'; items: StudioItem[] }
  | { type: 'UPDATE_PHOTO'; item: StudioItem }
  | { type: 'LOAD'; state: Partial<StudioEditorState> }
  | { type: 'RESET' };

function touch(state: StudioEditorState): StudioEditorState {
  return {
    ...state,
    isDirty: true,
    lastModified: Date.now(),
  };
}

/** The layout for these items, and which garments in it were placed automatically. */
function laidOut(
  items: StudioItem[],
  layout: BoardLayout,
  unfitted: string[]
): Pick<StudioEditorState, 'layout' | 'unfitted'> {
  const next = syncLayout(items, layout);
  const added = Object.keys(next).filter((id) => !layout[id]);
  return { layout: next, unfitted: [...unfitted.filter((id) => next[id]), ...added] };
}

function withItems(state: StudioEditorState, items: StudioItem[]): StudioEditorState {
  return { ...state, items, ...laidOut(items, state.layout, state.unfitted) };
}

/**
 * Centres a garment at a point and lets the board then move it, as little as it can,
 * so that all of it stays on the board.
 */
function pinned(state: StudioEditorState, itemId: string, at: BoardPoint): StudioEditorState {
  return {
    ...state,
    layout: movePlacement(state.layout, itemId, at),
    unfitted: state.unfitted.includes(itemId) ? state.unfitted : [...state.unfitted, itemId],
  };
}

function fitted(unfitted: string[], itemId: string): string[] {
  return unfitted.includes(itemId) ? unfitted.filter((id) => id !== itemId) : unfitted;
}

export function studioReducer(
  state: StudioEditorState,
  action: StudioAction
): StudioEditorState {
  switch (action.type) {
    case 'ADD_ITEM': {
      if (state.items.some((i) => i.id === action.item.id)) return state;
      const next = withItems(state, canonicalItemOrder([...state.items, action.item]));
      return touch(action.at ? pinned(next, action.item.id, action.at) : next);
    }
    case 'PIN_ITEM': {
      if (!state.layout[action.itemId]) return state;
      return touch(pinned(state, action.itemId, action.at));
    }
    case 'REMOVE_ITEM': {
      const next = state.items.filter((i) => i.id !== action.itemId);
      if (next.length === state.items.length) return state;
      return touch(withItems(state, next));
    }
    case 'TOGGLE_ITEM': {
      if (state.items.some((i) => i.id === action.item.id)) {
        return touch(
          withItems(
            state,
            state.items.filter((i) => i.id !== action.item.id)
          )
        );
      }
      return touch(withItems(state, canonicalItemOrder([...state.items, action.item])));
    }
    case 'PLACE_ITEM': {
      const layout = movePlacement(state.layout, action.itemId, action.placement);
      if (layout === state.layout) return state;
      // Placed by hand: the board leaves it where it was put.
      return touch({ ...state, layout, unfitted: fitted(state.unfitted, action.itemId) });
    }
    case 'FIT_ITEM': {
      // Finishing the automatic placement does not change the outfit.
      if (!state.unfitted.includes(action.itemId)) return state;
      return {
        ...state,
        layout: movePlacement(state.layout, action.itemId, action.placement),
        unfitted: fitted(state.unfitted, action.itemId),
      };
    }
    case 'RESTACK_ITEM': {
      const layout = restack(state.layout, action.itemId, action.direction);
      if (layout === state.layout) return state;
      return touch({ ...state, layout });
    }
    case 'SET_NAME': {
      if (state.name === action.name) return state;
      return touch({ ...state, name: action.name });
    }
    case 'SET_OCCASION': {
      if (state.occasion === action.occasion) return state;
      return touch({ ...state, occasion: action.occasion });
    }
    case 'TOGGLE_SEASON': {
      return touch({ ...state, seasons: toggleSeason(state.seasons, action.season) });
    }
    case 'REPLACE_CANVAS': {
      return touch(withItems(state, canonicalItemOrder(action.items)));
    }
    case 'UPDATE_PHOTO': {
      // A garment's photo changed (its background was removed): the outfit itself did not.
      const { id, thumbnail_url, image_url, medium_url } = action.item;
      if (!state.items.some((i) => i.id === id)) return state;
      return {
        ...state,
        items: state.items.map((i) =>
          i.id === id ? { ...i, thumbnail_url, image_url, medium_url } : i
        ),
      };
    }
    case 'LOAD': {
      const next = { ...state, ...action.state };
      return {
        ...next,
        ...laidOut(next.items, next.layout, []),
        isDirty: false,
      };
    }
    case 'RESET':
      return { ...INITIAL_STUDIO_STATE };
    default:
      return state;
  }
}
