'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import { Check, Loader2, Search } from 'lucide-react';

import { Input } from '@/components/ui/input';
import { useItems } from '@/lib/hooks/use-items';
import { cn } from '@/lib/utils';
import { GRID_PAGE_SIZE } from '@/lib/pagination';
import type { Item } from '@/lib/types';
import { useTranslations } from 'next-intl';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';


interface ItemPickerProps {
  selectedIds: Set<string>;
  onToggle: (item: Item) => void;
  hideNeedsWash?: boolean;
  filterType?: string;
  emptyMessage?: string;
  heightClass?: string;
}

function isUpdatingPhoto(item: Item): boolean {
  return item.status === 'processing' && !!item.processing_kind;
}

export function ItemPicker({
  selectedIds,
  onToggle,
  hideNeedsWash = true,
  filterType,
  emptyMessage,
  heightClass = 'h-[360px]',
}: ItemPickerProps) {
  const typeLabel = useTypeLabel();
  const t = useTranslations('outfits.itemPicker');
  const [searchQuery, setSearchQuery] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [page, setPage] = useState(1);
  const [accumulatedItems, setAccumulatedItems] = useState<Item[]>([]);
  const [accVersion, setAccVersion] = useState(0);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchQuery);
      setPage(1);
      setAccumulatedItems([]);
      setAccVersion((v) => v + 1);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  const { data: itemsData, isLoading, isFetching } = useItems(
    {
      search: debouncedSearch || undefined,
      is_archived: false,
      type: filterType,
      needs_wash: hideNeedsWash ? false : undefined,
    },
    page,
    GRID_PAGE_SIZE
  );

  const hasMore = itemsData?.has_more ?? false;

  useEffect(() => {
    if (itemsData?.items) {
      if (page === 1) {
        setAccumulatedItems(itemsData.items);
      } else {
        setAccumulatedItems((prev) => {
          const existingIds = new Set(prev.map((i) => i.id));
          const newItems = itemsData.items.filter(
            (i) => !existingIds.has(i.id)
          );
          return [...prev, ...newItems];
        });
      }
    }
  }, [itemsData?.items, page, accVersion]);

  // An item still being analysed, or whose analysis failed, cannot go into an outfit yet:
  // saving would refuse it, so it is left out. One whose photo is being updated (its
  // background removed, a rotation) stays in view, greyed out until it is ready.
  const items = (accumulatedItems.length > 0 ? accumulatedItems : itemsData?.items ?? []).filter(
    (item) => item.status === 'ready' || isUpdatingPhoto(item)
  );

  const loadMore = useCallback(() => {
    if (hasMore && !isFetching) {
      setPage((p) => p + 1);
    }
  }, [hasMore, isFetching]);

  // More pages load on scroll; a list too short to scroll, for instance because a whole
  // page was items still being analysed, loads the next page by itself.
  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el || !hasMore || isFetching) return;
    if (el.scrollHeight <= el.clientHeight + 100) loadMore();
  }, [items.length, hasMore, isFetching, loadMore]);

  const handleScroll = useCallback(
    (e: React.UIEvent<HTMLDivElement>) => {
      const target = e.target as HTMLDivElement;
      const nearBottom =
        target.scrollHeight - target.scrollTop <= target.clientHeight + 100;
      if (nearBottom) loadMore();
    },
    [loadMore]
  );

  return (
    <div className="flex flex-col gap-2">
      <div className="relative">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
        <Input
          placeholder={t('search')}
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          className="pl-9 h-9"
        />
      </div>

      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className={cn('overflow-y-auto py-2 -mx-1 px-1', heightClass)}
      >
        <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 gap-2">
          {items.map((item) => {
            const isSelected = selectedIds.has(item.id);
            const updating = isUpdatingPhoto(item);
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onToggle(item)}
                disabled={updating}
                aria-busy={updating || undefined}
                title={updating ? t('updatingPhoto') : undefined}
                className={cn(
                  'relative aspect-square rounded-lg overflow-hidden border-2 bg-white transition-all disabled:cursor-not-allowed',
                  isSelected
                    ? 'border-primary ring-2 ring-primary/20'
                    : 'border-border hover:border-muted-foreground/50'
                )}
              >
                {item.thumbnail_url || item.image_url ? (
                  <Image
                    src={(item.thumbnail_url || item.image_url)!}
                    alt={item.name || typeLabel(item.type)}
                    fill
                    className="object-contain"
                    sizes="(max-width: 640px) 33vw, 20vw"
                    loading="lazy"
                  />
                ) : (
                  <div className="w-full h-full flex items-center justify-center bg-muted">
                    <span className="text-xs text-muted-foreground">
                      {typeLabel(item.type)}
                    </span>
                  </div>
                )}
                {updating ? (
                  <div className="absolute inset-0 bg-background/60 flex items-center justify-center">
                    <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                    <span className="sr-only">{t('updatingPhoto')}</span>
                  </div>
                ) : isSelected && (
                  <div className="absolute inset-0 bg-primary/30 flex items-center justify-center">
                    <div className="rounded-full bg-primary p-1.5 shadow-lg">
                      <Check className="h-4 w-4 text-primary-foreground" />
                    </div>
                  </div>
                )}
                <div className="absolute bottom-0 left-0 right-0 bg-gradient-to-t from-black/70 to-transparent p-1.5">
                  <span className="text-[10px] sm:text-xs text-white font-medium truncate block">
                    {item.name ?? item.type}
                  </span>
                </div>
              </button>
            );
          })}
        </div>

        {isLoading && (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        )}

        {isFetching && !isLoading && (
          <div className="flex items-center justify-center py-4">
            <Loader2 className="h-4 w-4 animate-spin text-muted-foreground mr-2" />
            <span className="text-xs text-muted-foreground">
              {t('loadingMore')}
            </span>
          </div>
        )}

        {!isLoading && items.length === 0 && (
          <div className="text-center text-muted-foreground py-8">
            {debouncedSearch
              ? t('noMatch')
              : emptyMessage ?? t('noItems')}
          </div>
        )}

        {!isLoading && !hasMore && items.length > 0 && (
          <div className="text-center text-xs text-muted-foreground py-3">
            {t('showingAll', { count: items.length })}
          </div>
        )}
      </div>
    </div>
  );
}
