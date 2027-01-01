'use client';

import { Suspense, useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useLocale, useTranslations } from 'next-intl';
import { List as ListIcon, ArrowUpDown, CalendarDays, Plus, Search, CheckSquare, Tablet } from 'lucide-react';
import { toast } from 'sonner';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { OutfitCard } from '@/components/outfits/outfit-card';
import { OutfitCalendar } from '@/components/outfit-calendar';
import { BulkActionToolbar, BulkSelection } from '@/components/bulk-action-toolbar';
import {
  useBulkDeleteOutfits,
  useCalendarOutfits,
  useInfiniteOutfits,
  useOutfits,
  type BulkOutfitOperationParams,
  type Outfit,
  type OutfitFilters,
  type OutfitSort,
} from '@/lib/hooks/use-outfits';
import { cn, formatDateKey, formatShortDate, parseDateString } from '@/lib/utils';
import { useOccasionsMatching, useSeasonLabel } from '@/lib/hooks/use-translated-constants';
import { EACH_SEASON } from '@/lib/studio/seasons';
import { useUserToday } from '@/lib/hooks/use-user';
import { useAiUiEnabled } from '@/lib/hooks/use-features';
import { GRID_PAGE_SIZE } from '@/lib/pagination';

interface MonthRef {
  year: number;
  month: number;
}

function formatMonthParam(ref: MonthRef): string {
  return `${ref.year}-${String(ref.month).padStart(2, '0')}`;
}

function parseMonthParam(val: string | null): MonthRef | null {
  if (!val) return null;
  const [y, m] = val.split('-').map(Number);
  if (!y || !m || m < 1 || m > 12) return null;
  return { year: y, month: m };
}

function shiftMonth(ref: MonthRef, delta: number): MonthRef {
  const d = new Date(ref.year, ref.month - 1 + delta, 1);
  return { year: d.getFullYear(), month: d.getMonth() + 1 };
}

function outfitDateSet(outfits: Outfit[]): Set<string> {
  const set = new Set<string>();
  for (const o of outfits) {
    if (o.scheduled_for) set.add(o.scheduled_for);
  }
  return set;
}

function outfitsByDate(outfits: Outfit[]): Map<string, Outfit[]> {
  const map = new Map<string, Outfit[]>();
  for (const o of outfits) {
    if (!o.scheduled_for) continue;
    const arr = map.get(o.scheduled_for) ?? [];
    arr.push(o);
    map.set(o.scheduled_for, arr);
  }
  return map;
}

type FilterChip =
  | 'all'
  | 'my-looks'
  | 'worn'
  | 'pairings'
  | 'replacements'
  | 'ai';

type ViewMode = 'list' | 'calendar';

const CHIP_ORDER: FilterChip[] = [
  'all',
  'my-looks',
  'worn',
  'pairings',
  'replacements',
  'ai',
];

const CHIP_KEYS: Record<FilterChip, string> = {
  all: 'filters.all',
  'my-looks': 'filters.lookbook',
  worn: 'filters.worn',
  pairings: 'filters.pairings',
  replacements: 'filters.replacements',
  ai: 'filters.ai',
};

const EMPTY_KEYS: Record<FilterChip, string> = {
  all: 'empty.all',
  'my-looks': 'empty.myLooks',
  worn: 'empty.worn',
  pairings: 'empty.pairings',
  replacements: 'empty.replacements',
  ai: 'empty.ai',
};

const DEFAULT_SORT = 'newest';
// A Select item cannot have an empty value.
const ANY_SEASON = 'any';

function chipToFilters(
  chip: FilterChip,
  search: string,
  occasions: string[],
  notWorn: boolean,
): OutfitFilters {
  const filters: OutfitFilters = {};
  if (search) filters.search = search;
  if (search && occasions.length > 0) filters.occasions = occasions;
  switch (chip) {
    case 'my-looks':
      filters.is_lookbook = true;
      if (notWorn) filters.not_worn = true;
      return filters;
    case 'worn':
      filters.is_lookbook = false;
      filters.worn = true;
      return filters;
    case 'pairings':
      filters.has_source_item = true;
      return filters;
    case 'replacements':
      filters.is_replacement = true;
      return filters;
    case 'ai':
      filters.source = 'scheduled,on_demand';
      return filters;
    case 'all':
    default:
      return filters;
  }
}

function OutfitsPageContent() {
  const t = useTranslations('outfits');
  const tc = useTranslations('common');
  const tk = useTranslations('kiosk');
  const locale = useLocale();
  const router = useRouter();
  const searchParams = useSearchParams();
  const rawFilter = (searchParams.get('filter') as FilterChip) || 'all';
  const urlView: ViewMode = searchParams.get('view') === 'calendar' ? 'calendar' : 'list';
  const aiUiEnabled = useAiUiEnabled();
  const urlFilter: FilterChip =
    (urlView === 'calendar' && rawFilter === 'my-looks') ||
    (aiUiEnabled === false && rawFilter === 'pairings')
      ? 'all'
      : rawFilter;
  const chip: FilterChip = urlFilter;
  const chips = CHIP_ORDER.filter((c) => aiUiEnabled || c !== 'pairings');
  const view: ViewMode = urlView;
  const urlMonth = parseMonthParam(searchParams.get('month'));

  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [notWorn, setNotWorn] = useState(false);
  const [season, setSeason] = useState<string | undefined>(undefined);
  const seasonLabel = useSeasonLabel();
  const [sortBy, setSortBy] = useState<OutfitSort | undefined>(undefined);
  const [defaultChecked, setDefaultChecked] = useState(false);
  const todayKey = useUserToday()();
  // Null until the user or URL picks a month, so that the calendar follows the profile timezone
  // once it loads instead of freezing on the browser's month from the first render.
  const [pickedMonth, setPickedMonth] = useState<MonthRef | null>(urlMonth);
  const monthRef = useMemo<MonthRef>(() => {
    if (pickedMonth) return pickedMonth;
    const today = parseDateString(todayKey);
    return { year: today.getFullYear(), month: today.getMonth() + 1 };
  }, [pickedMonth, todayKey]);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [selectMode, setSelectMode] = useState(false);
  const [selection, setSelection] = useState<BulkSelection>({
    mode: 'none',
    selectedIds: new Set(),
    excludedIds: new Set(),
  });

  useEffect(() => {
    if (urlMonth && (urlMonth.year !== monthRef.year || urlMonth.month !== monthRef.month)) {
      setPickedMonth(urlMonth);
    }
  }, [urlMonth, monthRef.year, monthRef.month]);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 300);
    return () => clearTimeout(timer);
  }, [search]);

  const occasionsMatching = useOccasionsMatching();
  const filters = useMemo(() => {
    const chipFilters = chipToFilters(
      chip,
      debouncedSearch,
      occasionsMatching(debouncedSearch),
      notWorn,
    );
    return season ? { ...chipFilters, season } : chipFilters;
  }, [chip, debouncedSearch, occasionsMatching, notWorn, season]);

  const listFilters = useMemo(
    () => (chip === 'my-looks' && sortBy ? { ...filters, sort_by: sortBy } : filters),
    [chip, filters, sortBy],
  );
  const listQuery = useInfiniteOutfits(listFilters, GRID_PAGE_SIZE);
  const bulkDeleteOutfits = useBulkDeleteOutfits();

  // Clear selection when filters change, but not when another page loads, so that a selection
  // can span loaded pages.
  useEffect(() => {
    setSelection({ mode: 'none', selectedIds: new Set(), excludedIds: new Set() });
  }, [chip, debouncedSearch, notWorn, season]);

  useEffect(() => {
    if (view === 'calendar') {
      setSelectMode(false);
    }
  }, [view]);

  const calendarQuery = useCalendarOutfits(monthRef.year, monthRef.month);

  const lookbookProbe = useOutfits({ is_lookbook: true }, 1, 1);

  useEffect(() => {
    if (defaultChecked) return;
    if (urlFilter !== 'all' || urlView === 'calendar') {
      setDefaultChecked(true);
      return;
    }
    if (lookbookProbe.data) {
      if (lookbookProbe.data.total === 0) {
        const params = new URLSearchParams(searchParams.toString());
        params.set('filter', 'my-looks');
        router.replace(`/dashboard/outfits?${params.toString()}`);
      }
      setDefaultChecked(true);
    }
  }, [defaultChecked, lookbookProbe.data, urlFilter, urlView, searchParams, router]);

  const updateQuery = useCallback(
    (next: {
      filter?: FilterChip;
      view?: ViewMode;
      month?: MonthRef | null;
    }) => {
      const params = new URLSearchParams(searchParams.toString());

      if ('filter' in next) {
        if (!next.filter || next.filter === 'all') {
          params.delete('filter');
        } else {
          params.set('filter', next.filter);
        }
      }

      if ('view' in next) {
        if (!next.view || next.view === 'list') {
          params.delete('view');
        } else {
          params.set('view', next.view);
        }
      }

      if ('month' in next) {
        if (!next.month) {
          params.delete('month');
        } else {
          params.set('month', formatMonthParam(next.month));
        }
      }

      router.replace(
        `/dashboard/outfits${params.toString() ? `?${params}` : ''}`,
      );
    },
    [router, searchParams],
  );

  const handleChipClick = (next: FilterChip) => {
    const params = new URLSearchParams(searchParams.toString());
    if (next === 'all') {
      params.delete('filter');
    } else {
      params.set('filter', next);
    }
    setSelectedDate(null);
    router.replace(
      `/dashboard/outfits${params.toString() ? `?${params}` : ''}`,
    );
  };

  const handleViewChange = (next: ViewMode) => {
    setSelectedDate(null);
    const params = new URLSearchParams(searchParams.toString());
    if (next === 'calendar') {
      params.set('view', 'calendar');
      if (params.get('filter') === 'my-looks') {
        params.delete('filter');
      }
    } else {
      params.delete('view');
    }
    router.replace(
      `/dashboard/outfits${params.toString() ? `?${params}` : ''}`,
    );
  };

  const handleMonthChange = (year: number, month: number) => {
    const nextRef = { year, month };
    setPickedMonth(nextRef);
    setSelectedDate(null);
    updateQuery({ month: nextRef });
  };

  const handleShiftMonth = (delta: number) => {
    const nextRef = shiftMonth(monthRef, delta);
    setPickedMonth(nextRef);
    setSelectedDate(null);
    updateQuery({ month: nextRef });
  };

  const calendarOutfits: Outfit[] = calendarQuery.data?.outfits ?? [];
  const dateSet = useMemo(() => outfitDateSet(calendarOutfits), [calendarOutfits]);
  const dateMap = useMemo(() => outfitsByDate(calendarOutfits), [calendarOutfits]);
  const selectedDayOutfits: Outfit[] = selectedDate
    ? dateMap.get(selectedDate) ?? []
    : [];

  const outfits = useMemo(
    () => listQuery.data?.pages.flatMap((page) => page.outfits) ?? [],
    [listQuery.data],
  );
  const total = listQuery.data?.pages[0]?.total ?? 0;
  const listLoading = listQuery.isLoading;
  const listError = listQuery.isError;
  const calendarLoading = calendarQuery.isLoading;
  const calendarError = calendarQuery.isError;

  const handleToggleSelectMode = () => {
    setSelectMode((prev) => {
      if (prev) {
        setSelection({ mode: 'none', selectedIds: new Set(), excludedIds: new Set() });
      }
      return !prev;
    });
  };

  const handleSelect = (id: string, checked: boolean) => {
    setSelection((prev) => {
      if (prev.mode === 'all') {
        const next = new Set(prev.excludedIds);
        if (checked) {
          next.delete(id);
        } else {
          next.add(id);
        }
        return { ...prev, excludedIds: next };
      }
      const next = new Set(prev.selectedIds);
      if (checked) {
        next.add(id);
      } else {
        next.delete(id);
      }
      return { mode: next.size > 0 ? 'some' : 'none', selectedIds: next, excludedIds: new Set() };
    });
  };

  const handleSelectPage = () => {
    setSelection((prev) => {
      const pageFullySelected =
        (prev.mode === 'all' && prev.excludedIds.size === 0) ||
        (prev.mode === 'some' && prev.selectedIds.size === outfits.length && outfits.length > 0);
      if (pageFullySelected) {
        return { mode: 'none', selectedIds: new Set(), excludedIds: new Set() };
      }
      return { mode: 'some', selectedIds: new Set(outfits.map((o) => o.id)), excludedIds: new Set() };
    });
  };

  const handleSelectAllMatching = () => {
    setSelection({ mode: 'all', selectedIds: new Set(), excludedIds: new Set() });
  };

  const handleClearSelection = () => {
    setSelection({ mode: 'none', selectedIds: new Set(), excludedIds: new Set() });
  };

  const getBulkParams = (): BulkOutfitOperationParams => {
    if (selection.mode === 'all') {
      return {
        select_all: true,
        excluded_ids: Array.from(selection.excludedIds),
        filters,
      };
    }
    return { outfit_ids: Array.from(selection.selectedIds) };
  };

  const handleBulkDelete = async () => {
    const params = getBulkParams();
    try {
      const result = await bulkDeleteOutfits.mutateAsync(params);
      toast.success(t('bulkActions.deleteSuccess', { count: result.deleted }));
      if (result.failed > 0) {
        toast.error(t('bulkActions.deletePartialFailed', { count: result.failed }));
      }
      handleClearSelection();
    } catch {
      toast.error(t('bulkActions.deleteError'));
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">{t('title')}</h1>
          <p className="text-muted-foreground">{t('subtitle')}</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <div
            className="inline-flex rounded-full border-2 border-muted overflow-hidden"
            role="group"
            aria-label={t('viewToggle')}
          >
            <button
              type="button"
              onClick={() => handleViewChange('list')}
              aria-pressed={view === 'list'}
              className={cn(
                'inline-flex items-center gap-1.5 px-4 py-1.5 text-sm font-medium transition-colors',
                view === 'list'
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-background text-muted-foreground hover:text-foreground',
              )}
            >
              <ListIcon className="h-3.5 w-3.5" />
              {t('viewList')}
            </button>
            <button
              type="button"
              onClick={() => handleViewChange('calendar')}
              aria-pressed={view === 'calendar'}
              className={cn(
                'inline-flex items-center gap-1.5 px-4 py-1.5 text-sm font-medium transition-colors border-l-2 border-muted',
                view === 'calendar'
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-background text-muted-foreground hover:text-foreground',
              )}
            >
              <CalendarDays className="h-3.5 w-3.5" />
              {t('viewCalendar')}
            </button>
          </div>
          {view === 'list' && (
            <Button
              variant={selectMode ? 'secondary' : 'outline'}
              onClick={handleToggleSelectMode}
            >
              <CheckSquare className="h-4 w-4 mr-2" />
              {selectMode ? tc('cancel') : t('bulkActions.select')}
            </Button>
          )}
          <Button variant="outline" asChild>
            <Link href="/kiosk">
              <Tablet className="h-4 w-4 mr-2" />
              {tk('enter')}
            </Link>
          </Button>
          <Button asChild>
            <Link href="/dashboard/outfits/new">
              <Plus className="h-4 w-4 mr-2" />
              {t('newOutfit')}
            </Link>
          </Button>
        </div>
      </div>

      {view === 'list' && (
      <div className="flex items-center gap-3 flex-wrap">
        <div className="flex flex-wrap gap-2">
          {chips.map((c) => (
            <button
              key={c}
              type="button"
              onClick={() => handleChipClick(c)}
              className={cn(
                'inline-flex items-center rounded-full border-2 px-4 py-1.5 text-sm font-medium transition-all',
                chip === c
                  ? 'border-primary bg-primary/10 text-primary'
                  : 'border-muted bg-background hover:border-muted-foreground/50',
              )}
            >
              {t(CHIP_KEYS[c])}
            </button>
          ))}
        </div>

        <Select
          value={season ?? ANY_SEASON}
          onValueChange={(value) => setSeason(value === ANY_SEASON ? undefined : value)}
        >
          <SelectTrigger className="h-9 w-[170px]" aria-label={t('filters.season')}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ANY_SEASON}>{t('filters.anySeason')}</SelectItem>
            {EACH_SEASON.map((value) => (
              <SelectItem key={value} value={value}>
                {seasonLabel(value)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        {chip === 'my-looks' && (
          <div className="ml-auto flex items-center gap-2 flex-wrap">
            <button
              type="button"
              onClick={() => setNotWorn((value) => !value)}
              aria-pressed={notWorn}
              className={cn(
                'inline-flex h-9 items-center rounded-full border-2 px-3 text-sm font-medium transition-colors',
                notWorn
                  ? 'border-primary bg-primary/10 text-primary'
                  : 'border-muted bg-background text-muted-foreground hover:border-muted-foreground/50 hover:text-foreground',
              )}
            >
              {t('filters.notWorn')}
            </button>
            <Select
              value={sortBy ?? DEFAULT_SORT}
              onValueChange={(value) =>
                setSortBy(value === DEFAULT_SORT ? undefined : (value as OutfitSort))
              }
            >
              <SelectTrigger className="h-9 w-[190px]" aria-label={t('sort.label')}>
                <ArrowUpDown className="h-3.5 w-3.5 mr-1.5 shrink-0" />
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={DEFAULT_SORT}>{t('sort.newest')}</SelectItem>
                <SelectItem value="least_worn">{t('sort.leastWorn')}</SelectItem>
                <SelectItem value="worn_longest_ago">{t('sort.wornLongestAgo')}</SelectItem>
              </SelectContent>
            </Select>
            <div className="relative min-w-[220px]">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
              <Input
                placeholder={t('search')}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="pl-9 h-9"
              />
            </div>
          </div>
        )}

        {listQuery.data && (
          <Badge variant="outline" className="ml-auto">
            {t('totalCount', { count: total })}
          </Badge>
        )}
      </div>
      )}

      {view === 'list' ? (
        <>
          {listError ? (
            <div className="text-center py-8 text-destructive">{t('loadError')}</div>
          ) : listLoading ? (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
              {Array.from({ length: 8 }).map((_, i) => (
                <Skeleton key={i} className="aspect-[5/4] rounded-lg" />
              ))}
            </div>
          ) : outfits.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 px-4 text-center">
              <p className="text-muted-foreground mb-6 max-w-sm">
                {t(chip === 'my-looks' && notWorn ? 'empty.notWorn' : EMPTY_KEYS[chip])}
              </p>
              {chip === 'my-looks' && !notWorn && (
                <Button asChild>
                  <Link href="/dashboard/outfits/new">
                    <Plus className="h-4 w-4 mr-2" />
                    {t('newOutfit')}
                  </Link>
                </Button>
              )}
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
                {outfits.map((outfit) => {
                  const isSelected = selection.mode === 'all'
                    ? !selection.excludedIds.has(outfit.id)
                    : selection.selectedIds.has(outfit.id);
                  return (
                    <OutfitCard
                      key={outfit.id}
                      outfit={outfit}
                      selectMode={selectMode}
                      selected={isSelected}
                      onSelect={handleSelect}
                    />
                  );
                })}
              </div>
              {listQuery.hasNextPage && (
                <div className="flex justify-center pt-4">
                  <Button
                    variant="outline"
                    onClick={() => listQuery.fetchNextPage()}
                    disabled={listQuery.isFetchingNextPage}
                  >
                    {t('loadMore')}
                  </Button>
                </div>
              )}
            </>
          )}
        </>
      ) : (
        <div className="grid lg:grid-cols-[360px_1fr] gap-6">
          <Card className="h-fit">
            <CardContent className="p-4">
              {calendarLoading ? (
                <div className="space-y-4">
                  <div className="flex items-center justify-between mb-4">
                    <Skeleton className="h-8 w-8" />
                    <Skeleton className="h-6 w-32" />
                    <Skeleton className="h-8 w-8" />
                  </div>
                  <div className="grid grid-cols-7 gap-1">
                    {Array.from({ length: 35 }).map((_, i) => (
                      <Skeleton key={i} className="h-10 w-full rounded-md" />
                    ))}
                  </div>
                </div>
              ) : (
                <OutfitCalendar
                  year={monthRef.year}
                  month={monthRef.month}
                  outfits={calendarOutfits}
                  selectedDate={selectedDate ? parseDateString(selectedDate) : null}
                  onSelectDate={(d: Date) => setSelectedDate(formatDateKey(d))}
                  onMonthChange={handleMonthChange}
                />
              )}
            </CardContent>
          </Card>

          <div className="space-y-4">
            {calendarError ? (
              <div className="text-center py-8 text-destructive">{t('loadError')}</div>
            ) : calendarLoading ? (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {Array.from({ length: 4 }).map((_, i) => (
                  <Skeleton key={i} className="aspect-[5/4] rounded-lg" />
                ))}
              </div>
            ) : selectedDate && selectedDayOutfits.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-8 px-4 text-center">
                <CalendarDays className="h-8 w-8 text-muted-foreground mb-2" />
                <p className="text-sm text-muted-foreground">
                  {t('calendar.noOutfitsOnDay')}
                </p>
              </div>
            ) : (
              <>
                {selectedDate && (
                  <div className="border-b pb-3">
                    <h2 className="text-lg font-semibold">
                      {formatShortDate(selectedDate, locale)}
                    </h2>
                    <p className="text-sm text-muted-foreground">
                      {t('calendar.outfitCount', { count: selectedDayOutfits.length })}
                    </p>
                  </div>
                )}
                {!selectedDate && (
                  <p className="text-sm text-muted-foreground">
                    {t('calendar.monthlyCount', { count: calendarOutfits.length })}
                  </p>
                )}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {(selectedDate ? selectedDayOutfits : calendarOutfits).map((outfit) => (
                    <OutfitCard key={outfit.id} outfit={outfit} />
                  ))}
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {selectMode && (
        <BulkActionToolbar
          selection={selection}
          totalItems={total}
          pageItems={outfits.length}
          onSelectAll={handleSelectPage}
          onSelectAllMatching={handleSelectAllMatching}
          onClear={handleClearSelection}
          onDelete={handleBulkDelete}
          isDeleting={bulkDeleteOutfits.isPending}
          variant="outfits"
        />
      )}
    </div>
  );
}

export default function OutfitsPage() {
  return (
    <Suspense
      fallback={
        <div className="space-y-6">
          <Skeleton className="h-10 w-48" />
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
            {Array.from({ length: 8 }).map((_, i) => (
              <Skeleton key={i} className="aspect-[5/4] rounded-lg" />
            ))}
          </div>
        </div>
      }
    >
      <OutfitsPageContent />
    </Suspense>
  );
}
