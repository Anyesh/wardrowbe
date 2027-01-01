import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const book = vi.hoisted(() => ({ outfits: [] as unknown[], failed: false, more: vi.fn() }));
vi.mock('@/lib/hooks/use-outfits', () => ({
  useInfiniteOutfits: () => ({
    data: { pages: [{ outfits: book.outfits }] },
    hasNextPage: book.failed,
    isFetchNextPageError: book.failed,
    fetchNextPage: book.more,
    isPending: false,
    refetch: vi.fn(),
  }),
}));
const api = vi.hoisted(() => ({ wear: vi.fn(), create: vi.fn() }));
vi.mock('@/lib/hooks/use-studio', () => ({
  useWearToday: (id: string) => ({
    isPending: false,
    mutateAsync: (payload: object) => api.wear(id, payload),
  }),
  useCreateStudioOutfit: () => ({ isPending: false, mutateAsync: api.create }),
}));
vi.mock('@/lib/hooks/use-user', () => ({ useUserToday: () => () => '2026-12-29' }));
vi.mock('@/lib/studio/cutout', () => ({ loadCutout: () => new Promise(() => {}) }));

import KioskPage from '@/app/kiosk/page';
import { NO_FILTERS, filterOutfits, foldText, indexOutfits, kioskOutfits } from '@/lib/outfits/kiosk-search';
import { garmentKey, shuffle, shuffleSlots, slotItems, slotOfType, slotOptions, swapSlot } from '@/lib/outfits/kiosk-slots';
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
  it('finds an outfit by any colour of its garments', () => {
    const scarf = { ...garment('Scarf', 'scarf'), colors: ['navy', 'coral'] };
    const found = filterOutfits(index([A, outfit('S', [scarf])]), { ...NO_FILTERS, search: 'coral' });
    expect(ids(found)).toEqual(['S']);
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
    const suggested = outfit('suggested', [tee], day);
    const worn = outfit('worn', [jeans, polo], { ...day, cloned_from_outfit_id: 'A' });
    const changed = outfit('changed', [polo, chinos], { ...day, cloned_from_outfit_id: 'A' });
    expect(ids(kioskOutfits([suggested, worn, changed, A]))).toEqual(['A', 'suggested', 'changed']);
  });
  it('leaves out rejected and skipped outfits, without hiding a kept one with the same garments', () => {
    const day = { scheduled_for: '2026-12-01' };
    const rejected = outfit('rejected', [tee], { ...day, status: 'rejected' });
    const skipped = outfit('skipped', [polo], { status: 'skipped' });
    const accepted = outfit('accepted', [tee], { ...day, status: 'accepted' });
    const pending = outfit('pending', [polo], { ...day, status: 'pending' });
    expect(ids(kioskOutfits([rejected, skipped, accepted, pending]))).toEqual(['accepted', 'pending']);
  });
});

describe('kiosk slots', () => {
  const names = (options: { id: string }[][]) => options.map((items) => garmentKey(items as never));
  it('lists each garment once, the current one included', () => {
    expect(names(slotOptions(ALL, 'top', A))).toEqual(['Polo', 'Tee']);
    expect(names(slotOptions([A], 'top', B))).toEqual(['Polo', 'Tee']);
    expect(slotItems(A, 'shoes')).toEqual([]);
  });
  it('gives every garment a place, one without a known type included', () => {
    const slots = ['shirt', 'sweatshirt', 'cardigan', 'coat', 'skirt', 'dress', 'boots', 'bag', 'tights', 'hat', 'unknown'];
    expect(slots.map(slotOfType)).toEqual([
      'top', 'knit', 'knit', 'jacket', 'bottom', 'onePiece', 'shoes', 'bag', 'hosiery', 'other', 'other',
    ]);
  });
  it('changes one slot and leaves the others', () => {
    expect(garmentKey(swapSlot(C, 'top', slotItems(B, 'top')))).toBe('Blazer,Chinos,Tee');
  });
  it('shuffles around what is locked', () => {
    expect(garmentKey(shuffleSlots(ALL, A, ['top'], () => 0))).toBe('Chinos,Polo');
  });
  it('never shuffles to the same outfit', () => {
    expect(shuffle([A, B], 'A', () => 0)?.id).toBe('B');
    expect(shuffle([A], 'A')).toBeNull();
  });
});

describe('KioskPage', () => {
  beforeEach(() => {
    book.outfits = ALL;
    book.failed = false;
    window.scrollTo = vi.fn() as unknown as typeof window.scrollTo;
  });
  afterEach(() => vi.useRealTimers());

  const slot = (name: string) => within(screen.getByRole('region', { name: `slots.${name}` }));
  const heading = (name: string) => screen.getByRole('heading', { level: 2, name });

  const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

  it('changes one garment, and saves the outfit only when there is none like it', async () => {
    const D = outfit('D', [tee, chinos]);
    book.outfits = [...ALL, D];
    api.create.mockResolvedValue(outfit('Mine', [tee, jeans]));
    render(<KioskPage />);
    expect(screen.getByRole('button', { name: 'wear' })).toBeEnabled();
    fireEvent.click(slot('top').getByRole('button', { name: 'nextGarment' }));
    expect(heading('newMix')).toBeInTheDocument();
    expect(slot('bottom').getByText('Jeans')).toBeInTheDocument();
    await act(async () => press('save'));
    expect(api.create).toHaveBeenCalledWith({
      items: ['Tee', 'Jeans'], occasion: 'casual', seasons: ['summer'],
    });
    expect(heading('Mine')).toBeInTheDocument();
    // Another pair of trousers makes an outfit that is already there.
    fireEvent.click(slot('bottom').getByRole('button', { name: 'nextGarment' }));
    expect(heading('D')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'wear' })).toBeEnabled();
  });

  it('marks an outfit as worn today, once', async () => {
    api.wear.mockResolvedValue({});
    render(<KioskPage />);
    await act(async () => press('wear'));
    expect(api.wear).toHaveBeenCalledWith('A', { scheduled_for: '2026-12-29' });
    expect(screen.getByRole('button', { name: 'wornToday' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'open' }));
    const dialog = within(screen.getByRole('dialog', { name: 'A' }));
    expect(dialog.getByRole('button', { name: 'wornToday' })).toBeDisabled();
  });

  it('remembers every outfit marked as worn before the list has them', async () => {
    book.outfits = [A, B];
    api.wear.mockResolvedValue({});
    render(<KioskPage />);
    await act(async () => press('wear'));
    press('shuffle');
    expect(heading('B')).toBeInTheDocument();
    await act(async () => press('wear'));
    press('shuffle');
    expect(heading('A')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'wornToday' })).toBeDisabled();
  });

  it('says when some outfits are missing and tries again', () => {
    book.failed = true;
    render(<KioskPage />);
    expect(heading('A')).toBeInTheDocument();
    expect(book.more).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'retry' }));
    expect(book.more).toHaveBeenCalledOnce();
  });

  it('knows an outfit is worn today from its copy, and wears a dated one as a new copy', async () => {
    const copy = outfit('copy', [polo, jeans], {
      scheduled_for: '2026-12-29', cloned_from_outfit_id: 'A', feedback: { worn_at: '2026-12-29' },
    });
    const paired = outfit('Paired', [tee, chinos], { scheduled_for: '2026-04-10', occasion: 'pairing' });
    book.outfits = [copy, A, paired];
    api.create.mockResolvedValue({});
    render(<KioskPage />);
    expect(screen.getByRole('button', { name: 'wornToday' })).toBeDisabled();
    press('shuffle');
    expect(heading('Paired')).toBeInTheDocument();
    await act(async () => press('wear'));
    expect(api.create).toHaveBeenLastCalledWith({
      items: ['Tee', 'Chinos'], occasion: 'casual', seasons: ['summer'],
      name: 'Paired', scheduled_for: '2026-12-29', mark_worn: true,
    });
  });

  it('shows both pairs of shoes when an outfit has two, and steps past them together', () => {
    const vans = garment('Vans', 'sneakers');
    const sandals = garment('Sandals', 'sandals');
    book.outfits = [outfit('Beach', [polo, jeans, vans, sandals]), B];
    render(<KioskPage />);
    expect(slot('shoes').getByText('Vans + Sandals')).toBeInTheDocument();
    expect(slot('shoes').getByText('1 / 2')).toBeInTheDocument();
    fireEvent.click(slot('shoes').getByRole('button', { name: 'nextGarment' }));
    expect(slot('shoes').getByText('Boots')).toBeInTheDocument();
    expect(slot('top').getByText('Polo')).toBeInTheDocument();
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
    book.outfits = [C, A];
    render(<KioskPage />);
    const places = () => screen.getAllByRole('region').map((el) => el.getAttribute('aria-label'));
    expect(places()).toEqual(['slots.top', 'slots.jacket', 'slots.bottom']);
    press('shuffle');
    expect(places()).toEqual(['slots.top', 'slots.bottom']);
  });

  it('keeps a locked garment and releases it with show all', () => {
    render(<KioskPage />);
    fireEvent.click(slot('top').getByRole('button', { name: 'lock' }));
    expect(slot('top').getByRole('button', { name: 'nextGarment' })).toBeDisabled();
    press('shuffle');
    expect(slot('top').getByText('Polo')).toBeInTheDocument();
    expect(slot('bottom').getByText('Chinos')).toBeInTheDocument();
    press('showAll');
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
    book.outfits = [A, B];
    render(<KioskPage />);
    press('shuffle');
    expect(heading('B')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'nothing like this' } });
    expect(screen.getByText('noResults')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(2 * 60 * 1000));
    expect(screen.getByRole('textbox')).toHaveValue('');
    expect(heading('A')).toBeInTheDocument();
  });
});
