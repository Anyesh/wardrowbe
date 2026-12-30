// How the photos of a bulk upload are split into items. Every function returns a new value
// and keeps each photo in exactly one group, so no step can lose or double a photo.

// One main photo plus the extra ones the server allows per item.
export const MAX_PHOTOS_PER_ITEM = 5;

// Photo ids per item, main photo first.
export type PhotoGroups = readonly (readonly string[])[];

export function addPhotos(groups: PhotoGroups, ids: readonly string[]): PhotoGroups {
  return [...groups, ...ids.map((id) => [id])];
}

export function removePhotos(groups: PhotoGroups, ids: ReadonlySet<string>): PhotoGroups {
  return groups
    .map((group) => group.filter((id) => !ids.has(id)))
    .filter((group) => group.length > 0);
}

function touched(groups: PhotoGroups, ids: ReadonlySet<string>): PhotoGroups {
  return groups.filter((group) => group.some((id) => ids.has(id)));
}

// Selecting one photo of an item stands for the whole item, so this can exceed ids.size.
export function mergedSize(groups: PhotoGroups, ids: ReadonlySet<string>): number {
  return touched(groups, ids).reduce((total, group) => total + group.length, 0);
}

export function canMerge(groups: PhotoGroups, ids: ReadonlySet<string>): boolean {
  return touched(groups, ids).length > 1 && mergedSize(groups, ids) <= MAX_PHOTOS_PER_ITEM;
}

export function mergePhotos(groups: PhotoGroups, ids: ReadonlySet<string>): PhotoGroups {
  if (!canMerge(groups, ids)) return groups;
  const [first, ...rest] = touched(groups, ids);
  const merged = [first, ...rest].flat();
  return groups
    .filter((group) => !rest.includes(group))
    .map((group) => (group === first ? merged : group));
}

export function canSeparate(groups: PhotoGroups, ids: ReadonlySet<string>): boolean {
  return touched(groups, ids).some((group) => group.length > 1);
}

export function separatePhotos(groups: PhotoGroups, ids: ReadonlySet<string>): PhotoGroups {
  return groups.flatMap((group) => {
    const staying = group.filter((id) => !ids.has(id));
    const leaving = group.filter((id) => ids.has(id)).map((id) => [id]);
    return staying.length > 0 ? [staying, ...leaving] : leaving;
  });
}

export function canSetMain(groups: PhotoGroups, ids: ReadonlySet<string>): boolean {
  return ids.size === 1 && touched(groups, ids).some((group) => !ids.has(group[0]));
}

export function setMainPhoto(groups: PhotoGroups, id: string): PhotoGroups {
  return groups.map((group) =>
    group.includes(id) ? [id, ...group.filter((other) => other !== id)] : group
  );
}

// Items that already hold several photos are never taken apart, since the user may have made
// them; the AI only finds a place for photos still on their own. Photos can also be added or
// removed while it is thinking: a removed one stays out, and one it never saw stays put.
export function applySuggestion(groups: PhotoGroups, suggestion: PhotoGroups): PhotoGroups {
  return suggestion.reduce((current: PhotoGroups, suggested) => {
    const members = touched(current, new Set(suggested));
    const made = members.filter((group) => group.length > 1);
    // Between two items the user keeps apart, there is no telling where the rest belongs.
    if (made.length > 1) return current;

    const alone = suggested.filter((id) =>
      members.some((group) => group.length === 1 && group[0] === id)
    );
    const joined = [...(made[0] ?? []), ...alone];
    if (alone.length === 0 || joined.length < 2 || joined.length > MAX_PHOTOS_PER_ITEM) {
      return current;
    }
    return current.flatMap((group) => {
      if (group === members[0]) return [joined];
      return members.includes(group) ? [] : [group];
    });
  }, groups);
}
