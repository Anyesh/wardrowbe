'use client';

import { useLocale, useTranslations } from 'next-intl';
import { CalendarDays } from 'lucide-react';
import { useCalendar, type CalendarEvent } from '@/lib/hooks/use-calendar';
import { useOccasionLabel } from '@/lib/hooks/use-translated-constants';
import { cn } from '@/lib/utils';

function useEventTime(): (event: CalendarEvent) => string {
  const t = useTranslations('calendar');
  const locale = useLocale();
  return (event) => {
    // Without its offset, the time reads as the profile's own clock in any browser.
    const start = new Date(event.starts_at.slice(0, 19));
    const day = start.toLocaleDateString(locale, { weekday: 'short' });
    const time = event.all_day
      ? t('allDay')
      : start.toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });
    return `${day}, ${time}`;
  };
}

/** Today's and tomorrow's events to dress for. Shows nothing without a calendar. */
export function EventPicker({
  selectedId,
  onSelect,
}: {
  selectedId: string | null;
  onSelect: (event: CalendarEvent | null) => void;
}) {
  const t = useTranslations('calendar');
  const occasionLabel = useOccasionLabel();
  const eventTime = useEventTime();
  const { data: calendar } = useCalendar();

  if (calendar?.status === 'unavailable') {
    return <p className="text-sm text-muted-foreground">{t('unavailable')}</p>;
  }
  if (!calendar?.events?.length) return null;

  return (
    <div className="space-y-3" role="group" aria-label={t('pickEvent')}>
      <h2 className="font-semibold flex items-center gap-2">
        <CalendarDays className="h-4 w-4 text-primary" />
        {t('pickEvent')}
      </h2>
      <div className="grid gap-2 sm:grid-cols-2 max-h-64 overflow-y-auto">
        {calendar.events.map((event) => {
          const selected = event.id === selectedId;
          return (
            <button
              key={event.id}
              type="button"
              aria-pressed={selected}
              onClick={() => onSelect(selected ? null : event)}
              className={cn(
                'min-w-0 rounded-lg border p-3 text-left transition-colors',
                selected ? 'border-primary bg-primary/5' : 'hover:border-primary/60'
              )}
            >
              <span className="block truncate text-sm font-medium">{event.title || t('untitled')}</span>
              <span className="block truncate text-xs text-muted-foreground">
                {eventTime(event)}
                {event.occasion && ` · ${occasionLabel(event.occasion)}`}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
