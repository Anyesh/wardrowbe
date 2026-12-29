'use client';

import { useEffect, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Check, Loader2, Sparkles } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { ScrollArea } from '@/components/ui/scroll-area';
import type { GroupablePhoto } from '@/lib/hooks/use-photo-groups';
import {
  canMerge,
  canSeparate,
  canSetMain,
  MAX_PHOTOS_PER_ITEM,
  mergedSize,
  mergePhotos,
  separatePhotos,
  setMainPhoto,
  type PhotoGroups,
} from '@/lib/photo-groups';
import { cn } from '@/lib/utils';

export interface PreviewPhoto extends GroupablePhoto {
  preview: string;
}

interface PhotoGroupEditorProps {
  photos: PreviewPhoto[];
  groups: PhotoGroups;
  onGroupsChange: (update: (groups: PhotoGroups) => PhotoGroups) => void;
  onRemove: (ids: ReadonlySet<string>) => void;
  onClear: () => void;
  // Absent when the AI is turned off.
  onSuggest?: () => void;
  isSuggesting: boolean;
  disabled: boolean;
}

interface PhotoTileProps {
  photo: PreviewPhoto;
  isMain: boolean;
  isSelected: boolean;
  disabled: boolean;
  onToggle: () => void;
  register: (element: HTMLButtonElement | null) => void;
}

function PhotoTile({ photo, isMain, isSelected, disabled, onToggle, register }: PhotoTileProps) {
  const t = useTranslations('wardrobe.addItem.bulk.groups');
  return (
    <button
      ref={register}
      type="button"
      aria-pressed={isSelected}
      disabled={disabled}
      onClick={onToggle}
      className={cn(
        'relative h-20 w-20 shrink-0 overflow-hidden rounded-md bg-white outline-none transition-transform',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 active:scale-95 motion-reduce:transition-none',
        isSelected && 'ring-2 ring-primary ring-offset-1 ring-offset-background'
      )}
    >
      <img src={photo.preview} alt={photo.file.name} className="h-full w-full object-contain" />
      {isMain && (
        <span className="absolute inset-x-0 bottom-0 bg-foreground/75 py-px text-center text-[10px] font-medium text-background">
          {t('mainPhoto')}
        </span>
      )}
      {isSelected && (
        <span className="absolute right-1 top-1 rounded-full bg-primary p-0.5 text-primary-foreground">
          <Check className="h-3 w-3" aria-hidden />
        </span>
      )}
    </button>
  );
}

interface SelectionToolbarProps {
  groups: PhotoGroups;
  selected: ReadonlySet<string>;
  onChange: (update: (groups: PhotoGroups) => PhotoGroups) => void;
  onRemove: () => void;
}

function SelectionToolbar({ groups, selected, onChange, onRemove }: SelectionToolbarProps) {
  const t = useTranslations('wardrobe.addItem.bulk.groups');
  const isOverLimit = mergedSize(groups, selected) > MAX_PHOTOS_PER_ITEM;
  return (
    <div
      role="group"
      aria-label={t('selected', { count: selected.size })}
      className="flex flex-wrap items-center gap-2 rounded-md bg-primary/10 px-3 py-2"
    >
      <span className="mr-auto text-xs font-medium">{t('selected', { count: selected.size })}</span>
      <Button
        type="button"
        size="sm"
        disabled={!canMerge(groups, selected)}
        onClick={() => onChange((current) => mergePhotos(current, selected))}
      >
        {t('merge')}
      </Button>
      {canSeparate(groups, selected) && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => onChange((current) => separatePhotos(current, selected))}
        >
          {t('separate')}
        </Button>
      )}
      {canSetMain(groups, selected) && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => onChange((current) => setMainPhoto(current, Array.from(selected)[0]))}
        >
          {t('setMain')}
        </Button>
      )}
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="text-red-600 hover:text-red-600 dark:text-red-400 dark:hover:text-red-400"
        onClick={onRemove}
      >
        {t('remove')}
      </Button>
      {isOverLimit && (
        <p role="alert" className="w-full text-xs text-red-600 dark:text-red-400">{t('tooMany', { limit: MAX_PHOTOS_PER_ITEM })}</p>
      )}
    </div>
  );
}

// The photos of a bulk upload, sorted into the items they will become.
export function PhotoGroupEditor({
  photos,
  groups,
  onGroupsChange,
  onRemove,
  onClear,
  onSuggest,
  isSuggesting,
  disabled,
}: PhotoGroupEditorProps) {
  const t = useTranslations('wardrobe.addItem.bulk.groups');
  const tBulk = useTranslations('wardrobe.addItem.bulk');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const tiles = useRef(new Map<string, HTMLButtonElement>());
  const focusAfterChange = useRef<string | undefined>(undefined);
  const byId = new Map(photos.map((photo) => [photo.id, photo]));
  const isLocked = disabled || isSuggesting;

  // The toolbar goes away with the selection, and would take the keyboard focus with it.
  useEffect(() => {
    if (!focusAfterChange.current) return;
    tiles.current.get(focusAfterChange.current)?.focus();
    focusAfterChange.current = undefined;
  }, [groups]);

  const toggle = (id: string) =>
    setSelected((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const change = (update: (current: PhotoGroups) => PhotoGroups) => {
    focusAfterChange.current = groups.flat().find((id) => selected.has(id));
    onGroupsChange(update);
    setSelected(new Set());
  };

  const remove = () => {
    const ids = groups.flat();
    const isLeft = (id: string) => !selected.has(id);
    const firstRemoved = ids.findIndex((id) => selected.has(id));
    focusAfterChange.current =
      ids.slice(firstRemoved).find(isLeft) ?? ids.slice(0, firstRemoved).reverse().find(isLeft);
    onRemove(selected);
    setSelected(new Set());
  };

  const askAi = () => {
    setSelected(new Set());
    onSuggest?.();
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="mr-auto text-sm font-medium" aria-live="polite">
          {t('summary', { photos: photos.length, items: groups.length })}
        </p>
        {onSuggest && photos.length > 1 && (
          <Button type="button" size="sm" variant="secondary" onClick={askAi} disabled={isLocked}>
            {isSuggesting ? (
              <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden />
            ) : (
              <Sparkles className="mr-1.5 h-4 w-4 text-primary" aria-hidden />
            )}
            {isSuggesting ? t('suggesting') : t('suggest')}
          </Button>
        )}
        <Button type="button" variant="ghost" size="sm" onClick={onClear} disabled={isLocked}>
          {tBulk('clearAll')}
        </Button>
      </div>

      <ScrollArea className="h-[260px] rounded-md border">
        <ul className={cn('flex flex-wrap gap-2 p-2', isSuggesting && 'opacity-60')}>
          {groups.map((group, index) => (
            <li
              key={group[0]}
              aria-label={t('itemLabel', { number: index + 1, count: group.length })}
              className={cn(
                'flex max-w-full flex-wrap gap-1 rounded-lg p-1.5',
                group.length > 1 && 'bg-primary/10 ring-1 ring-inset ring-primary/30'
              )}
            >
              {group.map((id, position) => {
                const photo = byId.get(id);
                return (
                  photo && (
                    <PhotoTile
                      key={id}
                      photo={photo}
                      isMain={position === 0 && group.length > 1}
                      isSelected={selected.has(id)}
                      disabled={isLocked}
                      onToggle={() => toggle(id)}
                      register={(element) => {
                        if (element) tiles.current.set(id, element);
                        else tiles.current.delete(id);
                      }}
                    />
                  )
                );
              })}
            </li>
          ))}
        </ul>
      </ScrollArea>

      {/* Holds the toolbar's height, or the dialog would shift under the next tap. The labels
          are long enough in most languages to need two rows at any width. */}
      <div className="min-h-[6rem]">
        {selected.size > 0 ? (
          <SelectionToolbar groups={groups} selected={selected} onChange={change} onRemove={remove} />
        ) : (
          photos.length > 1 && <p className="text-xs text-muted-foreground">{t('hint')}</p>
        )}
      </div>
    </div>
  );
}
