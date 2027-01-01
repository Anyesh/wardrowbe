import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SuggestPage from '@/app/dashboard/suggest/page';
import { CalendarCard } from '@/components/calendar/calendar-card';
import { emptyApiGet } from './api-mocks';

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}));
vi.mock('@/lib/api', async (original) => ({ ...(await original<object>()), api }));

const EVENTS = [
  {
    id: 'e1',
    title: 'Dinner with Ana',
    starts_at: '2026-03-10T19:30:00+09:00',
    ends_at: '2026-03-10T21:00:00+09:00',
    all_day: false,
    occasion: 'dinner',
    time_of_day: 'evening',
  },
  {
    id: 'e2',
    title: '',
    starts_at: '2026-03-11T00:00:00+09:00',
    ends_at: '2026-03-12T00:00:00+09:00',
    all_day: true,
    occasion: null,
    time_of_day: 'full day',
  },
];

function show(page: ReactNode, calendar: object) {
  api.get.mockImplementation(async (url: string) =>
    url === '/calendar' ? calendar : url === '/weather/current' ? null : emptyApiGet(url)
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{page}</QueryClientProvider>);
}

beforeEach(() => vi.clearAllMocks());

describe('calendar settings', () => {
  it('connects an address, hides what is typed and forgets it afterwards', async () => {
    api.post.mockResolvedValue({ status: 'connected', events: [] });
    show(<CalendarCard />, { status: 'not_connected', events: [] });
    const input = await screen.findByLabelText('address');
    expect(input).toHaveAttribute('type', 'password');

    fireEvent.change(input, { target: { value: ' https://calendar.example/x.ics ' } });
    fireEvent.click(screen.getByRole('button', { name: 'connect' }));

    expect(await screen.findByText('isConnected')).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith('/calendar', { url: 'https://calendar.example/x.ics' });
  });

  it('disconnects a calendar, also one that cannot be read', async () => {
    api.delete.mockResolvedValue(undefined);
    show(<CalendarCard />, { status: 'unavailable', events: [] });
    expect(await screen.findByText('unavailable')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'disconnect' }));
    const input = await screen.findByLabelText('address');
    expect(input).toHaveValue('');
  });
});

describe('events on the suggest page', () => {
  it('sends the picked event and takes over its occasion', async () => {
    api.post.mockResolvedValue([]);
    show(<SuggestPage />, { status: 'connected', events: EVENTS });
    const event = await screen.findByRole('button', { name: /Dinner with Ana/ });
    expect(event).toHaveTextContent('Tue, 7:30');
    expect(screen.getByRole('button', { name: /untitled/ })).toHaveTextContent('Wed, allDay');

    fireEvent.click(event);
    expect(event).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'getSuggestion' }));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/outfits/suggest-options', {
        occasion: 'dinner',
        include_items: [],
        calendar_event_id: 'e1',
      })
    );
  });

  it('can be cleared, and leaves the event out then', async () => {
    api.post.mockResolvedValue([]);
    show(<SuggestPage />, { status: 'connected', events: EVENTS });
    const event = await screen.findByRole('button', { name: /Dinner with Ana/ });
    fireEvent.click(event);
    fireEvent.click(event);
    fireEvent.click(screen.getByRole('button', { name: 'getSuggestion' }));
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    expect(api.post.mock.calls[0][1]).not.toHaveProperty('calendar_event_id');
  });

  it('shows nothing without a calendar', async () => {
    show(<SuggestPage />, { status: 'not_connected', events: [] });
    await waitFor(() => expect(api.get).toHaveBeenCalledWith('/calendar'));
    expect(screen.queryByText('pickEvent')).not.toBeInTheDocument();
  });
});
