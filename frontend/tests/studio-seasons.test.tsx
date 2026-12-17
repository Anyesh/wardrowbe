import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/hooks/use-features', () => ({ useAiUiEnabled: () => true }));

import { DetailsPanel } from '@/components/studio/details-panel';
import { OutfitSeasons, SeasonChips } from '@/components/studio/season-chips';
import { INITIAL_STUDIO_STATE, studioReducer } from '@/lib/studio/editor-state';
import { normalizeSeasons, seasonsToSend, toggleSeason } from '@/lib/studio/seasons';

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

describe('seasonsToSend', () => {
  it('sends nothing when the seasons were not touched', () => {
    expect(seasonsToSend([], [])).toBeUndefined();
    expect(seasonsToSend(['fall', 'winter'], ['winter', 'fall'])).toBeUndefined();
    expect(seasonsToSend([], ['monsoon'])).toBeUndefined();
    expect(seasonsToSend(['all-season'], ['spring', 'summer', 'fall', 'winter'])).toBeUndefined();
  });

  it('sends the new list once a season is toggled', () => {
    expect(seasonsToSend(['summer'], [])).toEqual(['summer']);
    expect(seasonsToSend(['winter'], ['fall', 'winter'])).toEqual(['winter']);
    expect(seasonsToSend([], ['winter'])).toEqual([]);
    expect(seasonsToSend(['summer'], ['monsoon'])).toEqual(['summer']);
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

describe('DetailsPanel season', () => {
  it('lets an outfit be saved without a season', () => {
    render(
      <DetailsPanel
        items={[]}
        name=""
        occasion="casual"
        seasons={[]}
        onNameChange={vi.fn()}
        onOccasionChange={vi.fn()}
        onSeasonToggle={vi.fn()}
        onAiMerge={vi.fn()}
      />
    );

    expect(screen.getByRole('group', { name: 'season' })).toBeTruthy();
    expect(screen.getByText('season', { selector: 'label' }).textContent).toBe('season');
    expect(screen.queryByText('pickSeason')).toBeNull();
  });
});
