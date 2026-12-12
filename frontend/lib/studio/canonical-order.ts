import {
  ITEM_ROLE,
  LAYERABLE_TOP_TYPES,
  ROLE_VALUES,
  WORN_ALONE_TYPES,
} from '@/lib/generated/garment-vocabulary';

export { ITEM_ROLE };

export const CANONICAL_ROLE_ORDER = ROLE_VALUES;

const LAYERED_TOP_SLOT = 'layered_top';

// Mirrors backend ROLE_SLOTS: a suit takes its own slot so an overcoat can still go over it,
// and a one-piece claims the layered top's slot so a sweater never goes over a dress.
const ROLE_SLOTS: Record<string, readonly string[]> = {
  full_body: ['base_top', 'bottom', LAYERED_TOP_SLOT],
  suit: ['bottom', 'suit'],
};

export function slotsForType(type: string): readonly string[] {
  const role = ITEM_ROLE[type];
  if (!role || role === 'accessory') return [];
  // Mirrors backend _slots_for_type: a worn-alone layer clashes only with its own type.
  if (WORN_ALONE_TYPES.includes(type)) return [type];
  if (LAYERABLE_TOP_TYPES.includes(type)) return [LAYERED_TOP_SLOT];
  return ROLE_SLOTS[role] ?? [role];
}

export function coversUpperBody(type: string): boolean {
  return (
    slotsForType(type).includes('base_top') ||
    WORN_ALONE_TYPES.includes(type) ||
    LAYERABLE_TOP_TYPES.includes(type)
  );
}

const ROLE_SORT_INDEX: Record<string, number> = Object.fromEntries(
  CANONICAL_ROLE_ORDER.map((role, idx) => [role, idx])
);

export function canonicalItemOrder<T extends { id: string; type: string }>(
  items: T[]
): T[] {
  const originalPositions = new Map(items.map((item, idx) => [item.id, idx]));
  return [...items].sort((a, b) => {
    const roleA = ITEM_ROLE[a.type] ?? '';
    const roleB = ITEM_ROLE[b.type] ?? '';
    const idxA =
      ROLE_SORT_INDEX[roleA] ?? CANONICAL_ROLE_ORDER.length;
    const idxB =
      ROLE_SORT_INDEX[roleB] ?? CANONICAL_ROLE_ORDER.length;
    if (idxA !== idxB) return idxA - idxB;
    const layerA = LAYERABLE_TOP_TYPES.includes(a.type) ? 1 : 0;
    const layerB = LAYERABLE_TOP_TYPES.includes(b.type) ? 1 : 0;
    if (layerA !== layerB) return layerA - layerB;
    return (
      (originalPositions.get(a.id) ?? 0) -
      (originalPositions.get(b.id) ?? 0)
    );
  });
}
