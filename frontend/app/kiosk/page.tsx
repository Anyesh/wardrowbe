'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { Minimize2, Search, Shirt, Shuffle, X } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { KioskCard } from '@/components/kiosk/kiosk-card';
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
import { matchLocks, shuffle, type SlotLocks } from '@/lib/outfits/kiosk-slots';
import type { OutfitView } from '@/lib/outfits/kiosk-views';
import { GRID_PAGE_SIZE } from '@/lib/pagination';
import { EACH_SEASON } from '@/lib/studio/seasons';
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

  const { outfits, isLoading, isError, retry } = useKioskOutfits();
  const [filters, setFilters] = useState<KioskFilters>(NO_FILTERS);
  const [view, setView] = useState<(typeof VIEWS)[number]>('mix');
  const [locks, setLocks] = useState<SlotLocks>({});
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
  const found = useMemo(() => filterOutfits(index, filters), [index, filters]);
  const unlocked = useMemo(() => matchLocks(found, locks), [found, locks]);
  // Locks belong to the mixer; the grid has no way to show or release them.
  const results = view === 'mix' ? unlocked : found;
  const occasions = useMemo(
    () =>
      Array.from(new Set(outfits.map((outfit) => outfit.occasion))).sort((a, b) =>
        occasion(a).localeCompare(occasion(b))
      ),
    [outfits, occasion]
  );

  const changeFilters = useCallback((next: Partial<KioskFilters>) => {
    setFilters((prev) => ({ ...prev, ...next }));
    setShown(GRID_PAGE_SIZE);
    window.scrollTo({ top: 0 });
  }, []);

  const showAll = () => {
    changeFilters(NO_FILTERS);
    setLocks({});
  };

  useWakeLock();
  useIdle(() => {
    setOpen(null);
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

  // Same fallback as the mixer: its first outfit is on screen before any is picked.
  const currentIndex = results.findIndex((outfit) => outfit.id === currentId);
  const openIndex = currentIndex === -1 && view === 'mix' && results.length > 0 ? 0 : currentIndex;
  const showInViewer = (at: number) => {
    setCurrentId(results[at].id);
    setOpen('board');
  };
  const filtering = Boolean(
    filters.search.trim() ||
      filters.season ||
      filters.occasion ||
      (view === 'mix' && Object.values(locks).some((ids) => ids?.length))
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
                  'h-11 px-5 text-sm font-medium transition-colors',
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
          <Link
            href="/dashboard/outfits"
            aria-label={t('exit')}
            className="ml-auto inline-flex h-12 w-12 items-center justify-center rounded-md text-muted-foreground active:bg-muted"
          >
            <Minimize2 className="h-6 w-6" />
          </Link>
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
                disabled={results.length < 2}
                onClick={() => {
                  const next = shuffle(results, results[openIndex]?.id);
                  if (next) setCurrentId(next.id);
                }}
              >
                <Shuffle className="mr-2 h-5 w-5" aria-hidden="true" />
                {t('shuffle')}
              </Button>
            </div>
          )}
        </div>
      </header>

      <main className="flex min-h-0 flex-1 flex-col px-4 py-4 tablet:px-6 tablet:py-5">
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
        ) : view === 'mix' ? (
          <KioskMixer
            outfits={found}
            currentId={currentId}
            locks={locks}
            onCurrent={setCurrentId}
            onLocks={setLocks}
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
                    setCurrentId(outfit.id);
                    setOpen('board');
                  }}
                />
              ))}
            </div>
            <div ref={sentinel} />
          </>
        )}
      </main>

      {open && openIndex >= 0 && (
        <KioskViewer
          outfit={results[openIndex]}
          initialView={open}
          onPrevious={openIndex > 0 ? () => showInViewer(openIndex - 1) : undefined}
          onNext={openIndex < results.length - 1 ? () => showInViewer(openIndex + 1) : undefined}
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
