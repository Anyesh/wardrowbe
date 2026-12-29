'use client';

import type { CSSProperties } from 'react';
import { ChevronLeft, ChevronRight, Lock, Shirt, Unlock } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { ICON_BUTTON, KioskGallery } from '@/components/kiosk/kiosk-gallery';
import { colorSwatch } from '@/lib/colors';
import { useOutfitTitle } from '@/lib/hooks/use-outfit-title';
import {
  useColorLabel,
  useOccasionLabel,
  useTypeLabel,
} from '@/lib/hooks/use-translated-constants';
import {
  SLOTS,
  closestWith,
  matchLocks,
  slotItems,
  slotKey,
  slotOptions,
  type Slot,
  type SlotLocks,
} from '@/lib/outfits/kiosk-slots';
import type { OutfitView } from '@/lib/outfits/kiosk-views';
import type { Outfit, OutfitItem } from '@/lib/types';
import { cn } from '@/lib/utils';

interface KioskMixerProps {
  /** The outfits left by the search and the chips; never empty. */
  outfits: Outfit[];
  currentId: string | null;
  locks: SlotLocks;
  onCurrent: (id: string) => void;
  onLocks: (locks: SlotLocks) => void;
  onOpen: (view: OutfitView) => void;
}

/**
 * One saved outfit split into its garments. The arrows go to a saved outfit with another garment
 * in that slot, and a locked garment stays while the others change.
 */
export function KioskMixer({
  outfits,
  currentId,
  locks,
  onCurrent,
  onLocks,
  onOpen,
}: KioskMixerProps) {
  const t = useTranslations('kiosk');
  const getTitle = useOutfitTitle();
  const occasionLabel = useOccasionLabel();

  const matches = matchLocks(outfits, locks);
  const current = matches.find((outfit) => outfit.id === currentId) ?? matches[0];
  if (!current) return null;
  const title = getTitle(current);

  // Only what this outfit wears: an empty place for a dress would be there for most people for ever.
  const slots = SLOTS.filter((slot) => slotItems(current, slot).length > 0);
  const columns = slots.length > 4 ? 3 : Math.min(slots.length, 2);

  const renderSlot = (slot: Slot, span: Span) => {
    const items = slotItems(current, slot);
    // This slot's own lock is left out, so that its arrows never offer garments locked out elsewhere.
    const candidates = matchLocks(outfits, locks, slot);
    const options = slotOptions(candidates, slot);
    const position = options.indexOf(slotKey(current, slot));
    const locked = Boolean(locks[slot]?.length);

    const step = (delta: number) => {
      const next = options[(position + delta + options.length) % options.length];
      const outfit = next && closestWith(candidates, slot, next, current);
      if (outfit) onCurrent(outfit.id);
    };

    return (
      <SlotCard
        key={slot}
        name={t(`slots.${slot}`)}
        items={items}
        span={span}
        position={position}
        total={options.length}
        locked={locked}
        canStep={!locked && options.length > 1}
        onStep={step}
        onToggleLock={() => {
          // The outfit on screen has to stay, whichever one the wider or narrower results start with.
          onCurrent(current.id);
          onLocks({ ...locks, [slot]: locked ? undefined : items.map((item) => item.id) });
        }}
      />
    );
  };

  return (
    // A phone has no height for all of it: there the page scrolls, and on its side the preview stays.
    <div className="flex flex-col gap-3 landscape:grid landscape:grid-cols-[3fr_2fr] landscape:items-start tablet:grid tablet:min-h-0 tablet:flex-1 tablet:grid-rows-[2fr_3fr] tablet:landscape:grid-cols-[3fr_1.7fr] tablet:landscape:grid-rows-1 tablet:landscape:items-stretch">
      <section className="flex h-[45dvh] min-h-0 min-w-0 flex-col items-center landscape:sticky landscape:top-4 landscape:order-last landscape:h-[calc(100dvh-2rem)] tablet:h-auto tablet:landscape:static tablet:landscape:h-auto">
        {/* Keyed so that each outfit starts on its board. */}
        <KioskGallery key={current.id} outfit={current} title={title} onOpen={onOpen} />
        <h2 className="mt-3 max-w-full truncate text-xl font-semibold">{title}</h2>
        <p className="text-muted-foreground">{occasionLabel(current.occasion)}</p>
        <Palette items={current.items} />
      </section>

      <div
        className="grid min-h-0 min-w-0 auto-rows-[13rem] grid-cols-2 gap-3 tablet:auto-rows-fr tablet:grid-cols-[repeat(var(--columns),minmax(0,1fr))]"
        style={{ '--columns': columns } as CSSProperties}
      >
        {slots.map((slot, index) => {
          // The last one takes what is left of its row.
          const room = (of: number) => (index === slots.length - 1 ? of - (index % of) : 1);
          return renderSlot(slot, { phone: room(2), tablet: room(columns) });
        })}
      </div>
    </div>
  );
}

/** How many columns of the grid a card takes. */
interface Span {
  phone: number;
  tablet: number;
}

interface SlotCardProps {
  name: string;
  items: OutfitItem[];
  span: Span;
  position: number;
  total: number;
  locked: boolean;
  canStep: boolean;
  onStep: (delta: number) => void;
  onToggleLock: () => void;
}

function SlotCard({
  name,
  items,
  span,
  position,
  total,
  locked,
  canStep,
  onStep,
  onToggleLock,
}: SlotCardProps) {
  const t = useTranslations('kiosk');
  const typeLabel = useTypeLabel();
  const names = items.map((item) => item.name || typeLabel(item.type)).join(' + ');
  return (
    <section
      aria-label={name}
      style={{ '--phone': span.phone, '--tablet': span.tablet } as CSSProperties}
      className={cn(
        '[grid-column:span_var(--phone)] tablet:[grid-column:span_var(--tablet)]',
        'flex min-h-0 min-w-0 flex-col rounded-lg border bg-card p-2 text-card-foreground shadow-sm',
        locked && 'ring-2 ring-primary'
      )}
    >
      <div className="flex items-center justify-between pl-3">
        <h3 className="truncate text-sm font-semibold">{name}</h3>
        <button
          type="button"
          onClick={onToggleLock}
          aria-pressed={locked}
          aria-label={t('lock', { slot: name })}
          className={cn(ICON_BUTTON, 'h-11', locked && 'text-primary')}
        >
          {locked ? <Lock className="h-5 w-5" /> : <Unlock className="h-5 w-5" />}
        </button>
      </div>
      <div className="flex min-h-0 flex-1 items-center justify-between">
        <button
          type="button"
          disabled={!canStep}
          onClick={() => onStep(-1)}
          aria-label={t('previousGarment', { slot: name })}
          className={cn(ICON_BUTTON, 'w-9')}
        >
          <ChevronLeft className="h-6 w-6" />
        </button>
        <div className="flex h-full min-w-0 flex-1 items-center justify-center gap-2 rounded-md bg-white">
          {items.map((item) => {
            const photo = item.medium_url ?? item.image_url ?? item.thumbnail_url;
            return (
              <span key={item.id} className="flex h-full min-w-0 flex-1 items-center justify-center">
                {photo ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={photo} alt="" className="max-h-full max-w-full object-contain" />
                ) : (
                  <Shirt className="h-10 w-10 text-zinc-300" aria-hidden="true" />
                )}
              </span>
            );
          })}
        </div>
        <button
          type="button"
          disabled={!canStep}
          onClick={() => onStep(1)}
          aria-label={t('nextGarment', { slot: name })}
          className={cn(ICON_BUTTON, 'w-9')}
        >
          <ChevronRight className="h-6 w-6" />
        </button>
      </div>
      <div className="flex items-center justify-between gap-2 px-3 pb-1 pt-1 text-sm text-muted-foreground">
        <span className="truncate">{names}</span>
        <span className="shrink-0 tabular-nums">{`${position + 1} / ${total}`}</span>
      </div>
    </section>
  );
}

function Palette({ items }: { items: OutfitItem[] }) {
  const colorLabel = useColorLabel();
  const colors = Array.from(new Set(items.flatMap((item) => item.primary_color || [])));
  if (colors.length === 0) return null;
  return (
    <ul className="mt-2 flex flex-wrap justify-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
      {colors.map((color) => (
        <li key={color} className="flex items-center gap-1.5">
          <span
            className="h-4 w-4 rounded-full border"
            style={{ backgroundColor: colorSwatch(color) }}
          />
          {colorLabel(color)}
        </li>
      ))}
    </ul>
  );
}
