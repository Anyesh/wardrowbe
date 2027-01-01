'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { Search, Shirt, Shuffle, X } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { KioskAction } from '@/components/kiosk/kiosk-action';
import { KioskCard } from '@/components/kiosk/kiosk-card';
import { KioskInstall } from '@/components/kiosk/kiosk-install';
import { KioskMixer } from '@/components/kiosk/kiosk-mixer';
import { KioskViewer } from '@/components/kiosk/kiosk-viewer';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { useIdle, useKioskOutfits, useWakeLock } from '@/lib/hooks/use-kiosk';
import { useOutfitTitle } from '@/lib/hooks/use-outfit-title';
import {
  useColorLabel,
  useOccasionLabel,
  useSeasonLabel,
  useSubtypeLabel,
  useTypeLabel,
} from '@/lib/hooks/use-translated-constants';
import {
  NO_FILTERS,
  filterOutfits,
  indexOutfits,
  type KioskFilters,
} from '@/lib/outfits/kiosk-search';
import {
  SLOTS,
  garmentKey,
  isNewMix,
  newMix,
  shuffle,
  shuffleSlots,
  slotItems,
  slotOptions,
  type Slot,
} from '@/lib/outfits/kiosk-slots';
import type { OutfitView } from '@/lib/outfits/kiosk-views';
import { GRID_PAGE_SIZE } from '@/lib/pagination';
import { EACH_SEASON } from '@/lib/studio/seasons';
import type { Outfit, OutfitItem } from '@/lib/types';
import { cn } from '@/lib/utils';

// Left alone this long, the kiosk goes back to the full list for whoever comes next.
const IDLE_TIMEOUT = 2 * 60 * 1000;

const VIEWS = ['mix', 'all'] as const;

const GRID = 'grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-4';

export default function KioskPage() {
  const t = useTranslations('kiosk');
  const title = useOutfitTitle();
  const occasion = useOccasionLabel();
  const season = useSeasonLabel();
  const type = useTypeLabel();
  const subtype = useSubtypeLabel();
  const color = useColorLabel();

  const { outfits, history, isLoading, isError, retry, isIncomplete, retryRest } =
    useKioskOutfits();
  const [filters, setFilters] = useState<KioskFilters>(NO_FILTERS);
  const [view, setView] = useState<(typeof VIEWS)[number]>('mix');
  const [locked, setLocked] = useState<Slot[]>([]);
  // The garments picked one by one; null while the outfit on screen is a listed one.
  const [mix, setMix] = useState<OutfitItem[] | null>(null);
  // Shown at once, before the list has it.
  const [created, setCreated] = useState<Outfit | null>(null);
  // The day each outfit was last marked here, not a flag: the page can stay open for weeks.
  const [worn, setWorn] = useState<Record<string, string>>({});
  // The outfit on screen in the mixer, and the one last opened from the grid.
  const [currentId, setCurrentId] = useState<string | null>(null);
  // The picture the full-screen outfit starts on; null while it is closed.
  const [open, setOpen] = useState<OutfitView | null>(null);
  const [shown, setShown] = useState(GRID_PAGE_SIZE);
  const sentinel = useRef<HTMLDivElement>(null);

  const index = useMemo(
    () => indexOutfits(outfits, { title, occasion, season, type, subtype, color }),
    [outfits, title, occasion, season, type, subtype, color]
  );
  const results = useMemo(() => filterOutfits(index, filters), [index, filters]);
  const occasions = useMemo(
    () =>
      Array.from(new Set(outfits.map((outfit) => outfit.occasion))).sort((a, b) =>
        occasion(a).localeCompare(occasion(b))
      ),
    [outfits, occasion]
  );

  const changeFilters = useCallback((next: Partial<KioskFilters>) => {
    setFilters((prev) => ({ ...prev, ...next }));
    setMix(null);
    setLocked([]);
    setShown(GRID_PAGE_SIZE);
    window.scrollTo({ top: 0 });
  }, []);

  const showAll = () => changeFilters(NO_FILTERS);

  const show = (id: string) => {
    setCurrentId(id);
    setMix(null);
    setLocked([]);
  };

  useWakeLock();
  useIdle(() => {
    setOpen(null);
    setCurrentId(null);
    showAll();
    setView('mix');
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  }, IDLE_TIMEOUT);

  // Each card holds a canvas, so they are added as the list is scrolled, not all at once.
  const hasMore = shown < results.length;
  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasMore) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) setShown((count) => count + GRID_PAGE_SIZE);
      },
      { rootMargin: '600px' }
    );
    observer.observe(el);
    return () => observer.disconnect();
    // Observed again after each batch, because a sentinel still in view reports only once.
  }, [hasMore, shown, view]);

  const mixName = t('newMix');
  // What the mixer shows: a listed outfit, or the garments picked, which may make one again.
  const current = useMemo(() => {
    const known = created ? [...results, ...outfits, created] : [...results, ...outfits];
    if (!mix) return results.find((outfit) => outfit.id === currentId) ?? results[0];
    const key = garmentKey(mix);
    const base = known.find((outfit) => outfit.id === currentId) ?? known[0];
    return (
      known.find((outfit) => garmentKey(outfit.items) === key) ?? (base && newMix(base, mix, mixName))
    );
  }, [results, outfits, created, mix, currentId, mixName]);

  const openOutfit = view === 'mix' ? current : results.find((outfit) => outfit.id === currentId);
  const openIndex = results.findIndex((outfit) => outfit.id === openOutfit?.id);
  const showInViewer = (at: number) => {
    show(results[at].id);
    setOpen('board');
  };

  const handleSaved = (outfit: Outfit) => {
    setCreated(outfit);
    setCurrentId(outfit.id);
  };
  const actionFor = (outfit: Outfit) => (
    // Keyed so that one outfit's request never shows on the next.
    <KioskAction
      key={outfit.id}
      outfit={outfit}
      history={history}
      markedOn={worn[outfit.id] ?? null}
      onSaved={handleSaved}
      onWorn={(day) => setWorn((prev) => ({ ...prev, [outfit.id]: day }))}
    />
  );

  // With something locked, shuffling mixes the rest around it; otherwise it picks an outfit.
  const canShuffle =
    locked.length > 0 && current
      ? SLOTS.some(
          (slot) =>
            !locked.includes(slot) &&
            slotItems(current, slot).length > 0 &&
            slotOptions(results, slot, current).length > 1
        )
      : results.length > 1;
  const handleShuffle = () => {
    if (locked.length > 0 && current) {
      setMix(shuffleSlots(results, current, locked));
      return;
    }
    const next = shuffle(results, current?.id);
    if (next) show(next.id);
  };

  const filtering = Boolean(
    filters.search.trim() ||
      filters.season ||
      filters.occasion ||
      (view === 'mix' && (locked.length > 0 || (current && isNewMix(current))))
  );
  const showAllButton = filtering && (
    <Button variant="outline" size="lg" onClick={showAll}>
      {t('showAll')}
    </Button>
  );

  return (
    <div data-kiosk className={cn('flex min-h-dvh flex-col bg-background', view === 'mix' && 'tablet:h-dvh')}>
      <header className="z-40 shrink-0 space-y-3 border-b bg-background px-4 py-3 tablet:sticky tablet:top-0 tablet:px-6 tablet:py-4">
        <div className="flex flex-wrap items-center gap-3 sm:flex-nowrap">
          <h1 className="hidden text-2xl font-bold tracking-tight lg:block">{t('title')}</h1>
          <div className="flex shrink-0 overflow-hidden rounded-full border-2 border-muted" role="group" aria-label={t('modes.label')}>
            {VIEWS.map((v) => (
              <button
                key={v}
                type="button"
                onClick={() => {
                  setView(v);
                  window.scrollTo({ top: 0 });
                }}
                aria-pressed={view === v}
                className={cn(
                  'h-11 px-3 text-sm font-medium transition-colors sm:px-5',
                  view === v
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-background text-muted-foreground'
                )}
              >
                {t(`modes.${v}`)}
              </button>
            ))}
          </div>
          <div className="relative order-last basis-full sm:order-none sm:flex-1 sm:basis-0">
            <Search
              className="pointer-events-none absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-muted-foreground"
              aria-hidden="true"
            />
            <input
              type="text"
              inputMode="search"
              enterKeyHint="search"
              autoComplete="off"
              autoCorrect="off"
              spellCheck={false}
              value={filters.search}
              onChange={(e) => changeFilters({ search: e.target.value })}
              // The results are already there: the search key only puts the keyboard away.
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.nativeEvent.isComposing) e.currentTarget.blur();
              }}
              placeholder={t('searchPlaceholder')}
              aria-label={t('searchLabel')}
              className="h-12 w-full rounded-md border border-input bg-background pl-12 pr-12 text-base ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
            />
            {filters.search && (
              <button
                type="button"
                onClick={() => changeFilters({ search: '' })}
                aria-label={t('clearSearch')}
                className="absolute right-0 top-0 inline-flex h-12 w-12 items-center justify-center rounded-md text-muted-foreground active:bg-muted"
              >
                <X className="h-6 w-6" />
              </button>
            )}
          </div>
          <Button asChild variant="outline" size="lg" className="ml-auto px-3 sm:px-4">
            <Link href="/dashboard/outfits">{t('exit')}</Link>
          </Button>
        </div>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:gap-4">
          <div className="flex min-w-0 gap-2 overflow-x-auto [scrollbar-width:none] sm:flex-1 [&::-webkit-scrollbar]:hidden">
            <ChipRow
              label={t('seasons')}
              values={EACH_SEASON}
              selected={filters.season}
              labelFor={season}
              onSelect={(value) => changeFilters({ season: value })}
            />
            {occasions.length > 1 && (
              <ChipRow
                label={t('occasions')}
                values={occasions}
                selected={filters.occasion}
                labelFor={occasion}
                onSelect={(value) => changeFilters({ occasion: value })}
              />
            )}
          </div>
          {view === 'mix' && outfits.length > 0 && (
            <div className="flex shrink-0 items-center gap-2 max-sm:[&>button]:flex-1">
              <p className="hidden px-2 text-sm text-muted-foreground lg:block" aria-live="polite">
                {t('count', { count: results.length })}
              </p>
              {results.length > 0 && showAllButton}
              <Button
                size="lg"
                disabled={!canShuffle}
                onClick={handleShuffle}
              >
                <Shuffle className="mr-2 h-5 w-5" aria-hidden="true" />
                {t('shuffle')}
              </Button>
            </div>
          )}
        </div>
      </header>

      <main className="flex min-h-0 flex-1 flex-col px-4 py-4 tablet:px-6 tablet:py-5">
        {isIncomplete && (
          <div
            role="alert"
            className="mb-4 flex shrink-0 items-center justify-between gap-3 rounded-lg border bg-card px-4 py-2 text-card-foreground"
          >
            <p>{t('partialError')}</p>
            <Button variant="outline" className="h-11 shrink-0" onClick={() => retryRest()}>
              {t('retry')}
            </Button>
          </div>
        )}
        {isLoading ? (
          <div className={GRID} role="status" aria-label={t('loading')}>
            {Array.from({ length: 8 }).map((_, i) => (
              <Skeleton key={i} className="aspect-[4/5] rounded-lg" />
            ))}
          </div>
        ) : isError ? (
          <Message text={t('loadError')}>
            <Button size="lg" onClick={() => retry()}>
              {t('retry')}
            </Button>
          </Message>
        ) : outfits.length === 0 ? (
          <Message text={t('empty')} />
        ) : results.length === 0 ? (
          <Message text={t('noResults')}>{showAllButton}</Message>
        ) : view === 'mix' && current ? (
          <KioskMixer
            outfits={results}
            current={current}
            locked={locked}
            action={actionFor(current)}
            onChange={setMix}
            onLocked={setLocked}
            onOpen={setOpen}
          />
        ) : (
          <>
            <div className="mb-4 flex min-h-11 items-center justify-between">
              <p className="text-lg text-muted-foreground" aria-live="polite">
                {t('count', { count: results.length })}
              </p>
              {showAllButton}
            </div>
            <div className={GRID}>
              {results.slice(0, shown).map((outfit) => (
                <KioskCard
                  key={outfit.id}
                  outfit={outfit}
                  onOpen={() => {
                    show(outfit.id);
                    setOpen('board');
                  }}
                />
              ))}
            </div>
            <div ref={sentinel} />
          </>
        )}
      </main>

      <KioskInstall />

      {open && openOutfit && (
        <KioskViewer
          outfit={openOutfit}
          initialView={open}
          action={actionFor(openOutfit)}
          onPrevious={openIndex > 0 ? () => showInViewer(openIndex - 1) : undefined}
          onNext={
            openIndex >= 0 && openIndex < results.length - 1
              ? () => showInViewer(openIndex + 1)
              : undefined
          }
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

interface ChipRowProps {
  label: string;
  values: readonly string[];
  selected: string | null;
  labelFor: (value: string) => string;
  onSelect: (value: string | null) => void;
}

/** One choice at most; tapping the chosen one again clears it. No hover style, it sticks on touch. */
function ChipRow({ label, values, selected, labelFor, onSelect }: ChipRowProps) {
  return (
    <div className="flex shrink-0 gap-2" role="group" aria-label={label}>
      {values.map((value) => (
        <button
          key={value}
          type="button"
          onClick={() => onSelect(selected === value ? null : value)}
          aria-pressed={selected === value}
          className={cn(
            'h-11 shrink-0 rounded-full border-2 px-4 text-sm font-medium transition-all',
            selected === value
              ? 'border-primary bg-primary/10 text-primary'
              : 'border-muted bg-background'
          )}
        >
          {labelFor(value)}
        </button>
      ))}
    </div>
  );
}

function Message({ text, children }: { text: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-5 px-6 py-24 text-center">
      <Shirt className="h-14 w-14 text-muted-foreground" aria-hidden="true" />
      <p className="text-xl text-muted-foreground">{text}</p>
      {children}
    </div>
  );
}
