'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { api } from '@/lib/api';
import { queryKeys } from '@/lib/hooks/query-keys';
import { applySessionToken, useSetTokenIfAvailable } from '@/lib/hooks/use-session-token';

export interface CalendarEvent {
  id: string;
  title: string;
  // In the timezone of the profile, which is not always that of the browser.
  starts_at: string;
  ends_at: string;
  all_day: boolean;
  occasion: string | null;
  time_of_day: string;
}

// The address is never sent back: whoever has it can read the calendar.
export interface Calendar {
  status: 'not_connected' | 'connected' | 'unavailable';
  events: CalendarEvent[];
}

export function useCalendar() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.calendar,
    queryFn: () => api.get<Calendar>('/calendar'),
    enabled: status !== 'loading',
  });
}

export function useConnectCalendar() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: (url: string) => {
      applySessionToken(session);
      return api.post<Calendar>('/calendar', { url });
    },
    onSuccess: (calendar) => queryClient.setQueryData(queryKeys.calendar, calendar),
  });
}

export function useDisconnectCalendar() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: () => {
      applySessionToken(session);
      return api.delete<void>('/calendar');
    },
    onSuccess: () =>
      queryClient.setQueryData<Calendar>(queryKeys.calendar, { status: 'not_connected', events: [] }),
  });
}
