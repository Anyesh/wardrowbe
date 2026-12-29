import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const book = vi.hoisted(() => ({ outfits: [] as unknown[] }));
vi.mock('@/lib/hooks/use-outfits', () => ({
  useInfiniteOutfits: () => ({
    data: { pages: [{ outfits: book.outfits }] },
    hasNextPage: false,
    isPending: false,
    refetch: vi.fn(),
  }),
}));
vi.mock('@/lib/studio/cutout', () => ({ loadCutout: () => new Promise(() => {}) }));

import KioskPage from '@/app/kiosk/page';
import { NO_FILTERS, filterOutfits, foldText, indexOutfits, kioskOutfits } from '@/lib/outfits/kiosk-search';
import { closestWith, matchLocks, shuffle, slotItems, slotOfType, slotOptions } from '@/lib/outfits/kiosk-slots';
import type { Outfit } from '@/lib/types';

const garment = (id: string, type: string, primary_color = 'navy') => ({
  id, type, name: id, subtype: null, primary_color, colors: [], position: 0,
});
const outfit = (id: string, items: unknown[], extra = {}) =>
  ({ id, name: id, occasion: 'casual', seasons: ['summer'], items, ...extra }) as unknown as Outfit;

const polo = garment('Polo', 'polo');
const tee = garment('Tee', 't-shirt');
const jeans = garment('Jeans', 'jeans');
const chinos = garment('Chinos', 'pants');
const blazer = garment('Blazer', 'blazer');
const boots = garment('Boots', 'boots');

const A = outfit('A', [polo, jeans]);
const B = outfit('B', [tee, jeans, boots], { seasons: ['winter'], occasion: 'office' });
const C = outfit('C', [polo, chinos, blazer], { seasons: ['all-season'] });
const ALL = [A, B, C];

const same = (value: string) => value;
const index = (outfits: Outfit[]) =>
  indexOutfits(outfits, {
    title: (o) => o.name ?? '', occasion: same, season: same, type: same, subtype: same, color: same,
  });
const ids = (outfits: Outfit[]) => outfits.map((o) => o.id);

describe('kiosk search', () => {
  it('finds outfits by garment, every word counting', () => {
    expect(ids(filterOutfits(index(ALL), { ...NO_FILTERS, search: 'polo blaz' }))).toEqual(['C']);
  });
  it('ignores case and accents', () => {
    expect(foldText('Été')).toBe('ete');
  });
  it('keeps all-season outfits in every season', () => {
    expect(ids(filterOutfits(index(ALL), { ...NO_FILTERS, season: 'winter' }))).toEqual(['B', 'C']);
  });
  it('filters by occasion', () => {
    expect(ids(filterOutfits(index(ALL), { ...NO_FILTERS, occasion: 'office' }))).toEqual(['B']);
  });
});

describe('kiosk outfits', () => {
  it('lists the lookbook first and a worn copy only once its garments differ', () => {
    const day = { scheduled_for: '2026-12-01' };
    const suggested = outfit('suggested', [tee], { ...day, status: 'rejected' });
    const worn = outfit('worn', [jeans, polo], { ...day, cloned_from_outfit_id: 'A' });
    const changed = outfit('changed', [polo, chinos], { ...day, cloned_from_outfit_id: 'A' });
    expect(ids(kioskOutfits([suggested, worn, changed, A]))).toEqual(['A', 'suggested', 'changed']);
  });
});

describe('kiosk slots', () => {
  it('lists each garment once and leaves an empty slot empty', () => {
    expect(slotOptions(ALL, 'top')).toEqual(['Polo', 'Tee']);
    expect(slotOptions(ALL, 'shoes')).toEqual(['Boots']);
    expect(slotItems(A, 'shoes')).toEqual([]);
  });
  it('gives every garment a place, one without a known type included', () => {
    const slots = ['shirt', 'sweatshirt', 'cardigan', 'coat', 'skirt', 'dress', 'boots', 'bag', 'tights', 'hat', 'unknown'];
    expect(slots.map(slotOfType)).toEqual([
      'top', 'knit', 'knit', 'jacket', 'bottom', 'onePiece', 'shoes', 'bag', 'hosiery', 'other', 'other',
    ]);
  });
  it('keeps the outfits with every locked garment', () => {
    expect(ids(matchLocks(ALL, { top: ['Polo'], bottom: ['Chinos'] }))).toEqual(['C']);
    expect(ids(matchLocks(ALL, { top: ['Polo'], bottom: ['Chinos'] }, 'bottom'))).toEqual(['A', 'C']);
  });
  it('moves to the outfit that changes least', () => {
    const near = outfit('near', [tee, chinos, blazer]);
    expect(closestWith([B, near], 'top', 'Tee', C)?.id).toBe('near');
  });
  it('never shuffles to the same outfit', () => {
    expect(shuffle([A, B], 'A', () => 0)?.id).toBe('B');
    expect(shuffle([A], 'A')).toBeNull();
  });
});

describe('KioskPage', () => {
  beforeEach(() => {
    book.outfits = ALL;
    window.scrollTo = vi.fn() as unknown as typeof window.scrollTo;
  });
  afterEach(() => vi.useRealTimers());

  const slot = (name: string) => within(screen.getByRole('region', { name: `slots.${name}` }));
  const heading = (name: string) => screen.getByRole('heading', { level: 2, name });

  it('steps through garments and only shows saved outfits', () => {
    render(<KioskPage />);
    expect(heading('A')).toBeInTheDocument();
    fireEvent.click(slot('top').getByRole('button', { name: 'nextGarment' }));
    expect(heading('B')).toBeInTheDocument();
  });

  it('shows both pairs of shoes when an outfit has two, and steps past them together', () => {
    const vans = garment('Vans', 'sneakers');
    const sandals = garment('Sandals', 'sandals');
    book.outfits = [outfit('Beach', [polo, jeans, vans, sandals]), B];
    render(<KioskPage />);
    expect(slot('shoes').getByText('Vans + Sandals')).toBeInTheDocument();
    expect(slot('shoes').getByText('1 / 2')).toBeInTheDocument();
    fireEvent.click(slot('shoes').getByRole('button', { name: 'nextGarment' }));
    expect(heading('B')).toBeInTheDocument();
  });

  it('offers the photos beside the board and opens the one tapped', () => {
    book.outfits = [outfit('Shot', [polo], { photo_url: '/look.jpg', worn_photo_url: '/worn.jpg' }), B];
    const scrollTo = vi.fn();
    Element.prototype.scrollTo = scrollTo as unknown as typeof Element.prototype.scrollTo;
    render(<KioskPage />);
    expect(screen.getByText('views.board')).toBeInTheDocument();
    expect(screen.getByText('1 / 3')).toBeInTheDocument();
    const strip = screen.getByRole('img', { name: 'photoAlt.worn' }).closest('div')!;
    Object.defineProperty(strip, 'clientWidth', { value: 400 });
    // Back from the first picture wraps round to the last, as the garment arrows do.
    fireEvent.click(screen.getByRole('button', { name: 'previousPicture' }));
    expect(scrollTo).toHaveBeenCalledWith({ left: 800, behavior: 'smooth' });
    strip.scrollLeft = 800;
    fireEvent.scroll(strip);
    expect(screen.getByText('views.worn')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('img', { name: 'photoAlt.worn' }));
    const dialog = within(screen.getByRole('dialog', { name: 'Shot' }));
    expect(dialog.getByRole('img', { name: 'photoAlt.worn' })).toHaveAttribute('src', '/worn.jpg');
    fireEvent.click(dialog.getByRole('button', { name: 'next' }));
    expect(within(screen.getByRole('dialog', { name: 'B' })).queryByRole('group')).toBeNull();
  });

  it('shows a place only for what the outfit wears', () => {
    render(<KioskPage />);
    const places = () => screen.getAllByRole('region').map((el) => el.getAttribute('aria-label'));
    expect(places()).toEqual(['slots.top', 'slots.bottom']);
    fireEvent.click(slot('bottom').getByRole('button', { name: 'nextGarment' }));
    expect(heading('C')).toBeInTheDocument();
    expect(places()).toEqual(['slots.top', 'slots.jacket', 'slots.bottom']);
  });

  it('keeps a locked garment and releases it with show all', () => {
    render(<KioskPage />);
    fireEvent.click(slot('top').getByRole('button', { name: 'lock' }));
    expect(slot('top').getByRole('button', { name: 'nextGarment' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'shuffle' }));
    expect(heading('C')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'showAll' }));
    expect(slot('top').getByRole('button', { name: 'nextGarment' })).toBeEnabled();
  });

  it('searches the grid and opens an outfit', () => {
    render(<KioskPage />);
    fireEvent.click(screen.getByRole('button', { name: 'modes.all' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'boots' } });
    const card = screen.getByRole('main').querySelector('canvas')!.closest('button')!;
    expect(card).toHaveTextContent('B');
    fireEvent.click(card);
    expect(screen.getByRole('dialog', { name: 'B' })).toBeInTheDocument();
  });

  it('starts over when nobody touches it', () => {
    vi.useFakeTimers();
    render(<KioskPage />);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'nothing like this' } });
    expect(screen.getByText('noResults')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(2 * 60 * 1000));
    expect(screen.getByRole('textbox')).toHaveValue('');
    expect(heading('A')).toBeInTheDocument();
  });
});
