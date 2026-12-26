// A unit is what becomes one item: a lone file, or every photo of a group. The server saves a
// group from a single request, so a unit is never spread over two of them.

export function toUnits<T>(entries: readonly T[], groupKeyOf: (entry: T) => string | undefined): T[][] {
  const units: T[][] = [];
  const byKey = new Map<string, T[]>();
  for (const entry of entries) {
    const key = groupKeyOf(entry);
    const existing = key ? byKey.get(key) : undefined;
    if (existing) {
      existing.push(entry);
      continue;
    }
    const unit = [entry];
    units.push(unit);
    if (key) byKey.set(key, unit);
  }
  return units;
}

interface PackLimits<T> {
  maxFiles: number;
  maxBytes?: number;
  sizeOf?: (entry: T) => number;
}

// Fills each request up to the limits. A unit over them on its own still goes out, alone:
// a single oversized file or group must make progress, not stall forever.
export function packUnits<T>(
  units: readonly T[][],
  { maxFiles, maxBytes = Infinity, sizeOf = () => 0 }: PackLimits<T>
): T[][] {
  const packs: T[][] = [];
  let files = 0;
  let bytes = 0;
  for (const unit of units) {
    const unitBytes = unit.reduce((total, entry) => total + sizeOf(entry), 0);
    const fits = files + unit.length <= maxFiles && bytes + unitBytes <= maxBytes;
    if (packs.length === 0 || !fits) {
      packs.push([]);
      files = 0;
      bytes = 0;
    }
    packs[packs.length - 1].push(...unit);
    files += unit.length;
    bytes += unitBytes;
  }
  return packs;
}
