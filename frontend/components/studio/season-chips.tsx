'use client';

import React from 'react';
import { CalendarRange, Flower2, Leaf, Snowflake, Sun } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { SEASON_VALUES } from '@/lib/generated/garment-vocabulary';
import { useSeasonLabel } from '@/lib/hooks/use-translated-constants';
import { cn } from '@/lib/utils';

const SEASON_ICONS: Record<string, typeof Sun> = {
  spring: Flower2,
  summer: Sun,
  fall: Leaf,
  winter: Snowflake,
};

function seasonIcon(season: string, className: string): React.ReactNode {
  const Icon = SEASON_ICONS[season] ?? CalendarRange;
  return <Icon className={className} aria-hidden="true" />;
}

// Laid out and coloured like the occasion chips beside them, but several can be on.
const SEASON_COLORS: Record<(typeof SEASON_VALUES)[number], string> = {
  spring:
    'hover:border-pink-400 hover:bg-pink-50 data-[selected=true]:border-pink-500 data-[selected=true]:bg-pink-50 data-[selected=true]:text-pink-700',
  summer:
    'hover:border-amber-400 hover:bg-amber-50 data-[selected=true]:border-amber-500 data-[selected=true]:bg-amber-50 data-[selected=true]:text-amber-700',
  fall:
    'hover:border-orange-400 hover:bg-orange-50 data-[selected=true]:border-orange-500 data-[selected=true]:bg-orange-50 data-[selected=true]:text-orange-700',
  winter:
    'hover:border-sky-400 hover:bg-sky-50 data-[selected=true]:border-sky-500 data-[selected=true]:bg-sky-50 data-[selected=true]:text-sky-700',
  'all-season':
    'hover:border-zinc-400 hover:bg-zinc-50 data-[selected=true]:border-zinc-500 data-[selected=true]:bg-zinc-50 data-[selected=true]:text-zinc-700',
};

interface SeasonChipsProps {
  selected: readonly string[];
  onToggle: (season: string) => void;
  /** Names the group for screen readers. */
  label: string;
}

export function SeasonChips({ selected, onToggle, label }: SeasonChipsProps) {
  const seasonLabel = useSeasonLabel();
  return (
    <div className="flex flex-wrap gap-2" role="group" aria-label={label}>
      {SEASON_VALUES.map((season) => {
        const on = selected.includes(season);
        return (
          <button
            key={season}
            type="button"
            onClick={() => onToggle(season)}
            aria-pressed={on}
            data-selected={on}
            className={cn(
              'inline-flex items-center gap-2 px-4 py-2.5 rounded-full border-2 transition-all',
              'border-muted bg-background',
              SEASON_COLORS[season],
              'focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-primary/50'
            )}
          >
            {seasonIcon(season, 'h-4 w-4')}
            <span className="text-sm font-medium">{seasonLabel(season)}</span>
          </button>
        );
      })}
    </div>
  );
}

interface OutfitSeasonsProps {
  seasons: readonly string[] | undefined;
  /** 'icons' fits a card: one small icon per season, named for screen readers and on hover. */
  variant?: 'icons' | 'badges';
  className?: string;
}

/** The seasons an outfit suits; nothing for an outfit saved without any. */
export function OutfitSeasons({ seasons, variant = 'badges', className }: OutfitSeasonsProps) {
  const seasonLabel = useSeasonLabel();
  if (!seasons || seasons.length === 0) return null;
  const names = seasons.map((season) => seasonLabel(season));

  if (variant === 'icons') {
    return (
      <span
        className={cn('inline-flex items-center gap-1 text-muted-foreground', className)}
        title={names.join(', ')}
      >
        {seasons.map((season) => (
          <React.Fragment key={season}>{seasonIcon(season, 'h-3.5 w-3.5')}</React.Fragment>
        ))}
        <span className="sr-only">{names.join(', ')}</span>
      </span>
    );
  }

  return (
    <span className={cn('inline-flex flex-wrap items-center gap-1.5', className)}>
      {seasons.map((season, index) => (
        <Badge key={season} variant="outline" className="gap-1 font-normal">
          {seasonIcon(season, 'h-3 w-3')}
          {names[index]}
        </Badge>
      ))}
    </span>
  );
}
