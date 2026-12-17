import { SEASON_VALUES } from '@/lib/generated/garment-vocabulary';

export const ALL_SEASON = 'all-season';
export const EACH_SEASON = SEASON_VALUES.filter((season) => season !== ALL_SEASON);

// Mirrors normalize_seasons in backend/app/schemas/outfit.py.
export function normalizeSeasons(values: readonly string[]): string[] {
  const chosen = new Set(values);
  if (chosen.has(ALL_SEASON) || EACH_SEASON.every((season) => chosen.has(season))) {
    return [ALL_SEASON];
  }
  return EACH_SEASON.filter((season) => chosen.has(season));
}

export function seasonsToSend(
  current: readonly string[],
  loaded: readonly string[]
): string[] | undefined {
  const untouched = normalizeSeasons(loaded);
  const unchanged =
    current.length === untouched.length &&
    current.every((season, index) => season === untouched[index]);
  return unchanged ? undefined : [...current];
}

export function toggleSeason(current: readonly string[], season: string): string[] {
  if (season === ALL_SEASON) {
    return current.includes(ALL_SEASON) ? [] : [ALL_SEASON];
  }
  const seasons = current.filter((s) => s !== ALL_SEASON);
  return normalizeSeasons(
    seasons.includes(season) ? seasons.filter((s) => s !== season) : [...seasons, season]
  );
}
