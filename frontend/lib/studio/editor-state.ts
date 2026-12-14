import {
  movePlacement,
  restack,
  syncLayout,
  type BoardLayout,
  type BoardPlacement,
} from '@/lib/studio/board-layout';
import { canonicalItemOrder } from '@/lib/studio/canonical-order';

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
  name: string;
  occasion: string | null;
  isDirty: boolean;
  lastModified: number;
}

export const INITIAL_STUDIO_STATE: StudioEditorState = {
  items: [],
  layout: {},
  name: '',
  occasion: null,
  isDirty: false,
  lastModified: 0,
};

export type StudioAction =
  | { type: 'ADD_ITEM'; item: StudioItem }
  | { type: 'REMOVE_ITEM'; itemId: string }
  | { type: 'TOGGLE_ITEM'; item: StudioItem }
  | {
      type: 'PLACE_ITEM';
      itemId: string;
      placement: Partial<Omit<BoardPlacement, 'z'>>;
    }
  | { type: 'RESTACK_ITEM'; itemId: string; direction: 1 | -1 }
  | { type: 'SET_NAME'; name: string }
  | { type: 'SET_OCCASION'; occasion: string }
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

function withItems(state: StudioEditorState, items: StudioItem[]): StudioEditorState {
  return { ...state, items, layout: syncLayout(items, state.layout) };
}

export function studioReducer(
  state: StudioEditorState,
  action: StudioAction
): StudioEditorState {
  switch (action.type) {
    case 'ADD_ITEM': {
      if (state.items.some((i) => i.id === action.item.id)) return state;
      return touch(withItems(state, canonicalItemOrder([...state.items, action.item])));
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
      return touch({ ...state, layout });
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
        layout: syncLayout(next.items, next.layout),
        isDirty: false,
      };
    }
    case 'RESET':
      return { ...INITIAL_STUDIO_STATE };
    default:
      return state;
  }
}
