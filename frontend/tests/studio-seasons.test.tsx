import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { OutfitSeasons, SeasonChips } from '@/components/studio/season-chips';
import { INITIAL_STUDIO_STATE, studioReducer } from '@/lib/studio/editor-state';
import { normalizeSeasons, toggleSeason } from '@/lib/studio/seasons';

describe('normalizeSeasons', () => {
  it('keeps known seasons in calendar order, once each', () => {
    expect(normalizeSeasons(['winter', 'fall', 'winter', 'monsoon'])).toEqual(['fall', 'winter']);
  });

  it('reads the four seasons together as all-season, like the server', () => {
    expect(normalizeSeasons(['spring', 'summer', 'fall', 'winter'])).toEqual(['all-season']);
    expect(normalizeSeasons(['summer', 'all-season'])).toEqual(['all-season']);
  });
});

describe('toggleSeason', () => {
  it('switches a season on and off', () => {
    expect(toggleSeason([], 'fall')).toEqual(['fall']);
    expect(toggleSeason(['fall'], 'winter')).toEqual(['fall', 'winter']);
    expect(toggleSeason(['fall', 'winter'], 'fall')).toEqual(['winter']);
  });

  it('lets all-season and the single seasons replace each other', () => {
    expect(toggleSeason(['fall', 'winter'], 'all-season')).toEqual(['all-season']);
    expect(toggleSeason(['all-season'], 'summer')).toEqual(['summer']);
    expect(toggleSeason(['all-season'], 'all-season')).toEqual([]);
  });
});

describe('studioReducer seasons', () => {
  it('starts without seasons and marks the outfit changed when one is picked', () => {
    expect(INITIAL_STUDIO_STATE.seasons).toEqual([]);
    const next = studioReducer(INITIAL_STUDIO_STATE, { type: 'TOGGLE_SEASON', season: 'summer' });
    expect(next.seasons).toEqual(['summer']);
    expect(next.isDirty).toBe(true);
  });
});

describe('SeasonChips', () => {
  it('shows which seasons are on and reports a click', () => {
    const onToggle = vi.fn();
    render(<SeasonChips selected={['winter']} onToggle={onToggle} label="Season" />);

    expect(screen.getByRole('group', { name: 'Season' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'winter' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'summer' })).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(screen.getByRole('button', { name: 'fall' }));
    expect(onToggle).toHaveBeenCalledWith('fall');
  });
});

describe('OutfitSeasons', () => {
  it('names the seasons of an outfit on a card', () => {
    render(<OutfitSeasons seasons={['fall', 'winter']} variant="icons" />);
    expect(screen.getByText('fall, winter')).toBeTruthy();
  });

  it('shows nothing for an outfit saved without seasons', () => {
    const { container } = render(<OutfitSeasons seasons={[]} />);
    expect(container.textContent).toBe('');
  });
});
