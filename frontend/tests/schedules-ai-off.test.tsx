import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DashboardPage from '@/app/dashboard/page'
import NotificationsPage from '@/app/dashboard/notifications/page'
import { useScheduledOutfitsEnabled, useUserNotificationChannelsEnabled } from '@/lib/hooks/use-features'
import { useSchedules, type Schedule } from '@/lib/hooks/use-notifications'

vi.mock('next/image', () => ({ default: () => null }))
vi.mock('@/lib/hooks/use-translated-constants', () => ({
  useColorLabel: () => (c: string) => c,
  useStyleLabel: () => (s: string) => s,
  useOccasionLabel: () => (o: string) => o,
  useOccasions: () => [],
  useWeatherConditionLabel: () => (c: string) => c,
  useTypeLabel: () => (t: string) => t,
}))
vi.mock('@/lib/hooks/use-features', () => ({
  useAiUiEnabled: () => true,
  useScheduledOutfitsEnabled: vi.fn(),
  useUserNotificationChannelsEnabled: vi.fn(() => true),
}))
vi.mock('@/lib/hooks/use-notifications', () => {
  const mutation = () => ({ mutateAsync: vi.fn(), isPending: false })
  return {
    useSchedules: vi.fn(),
    useNotificationSettings: () => ({ data: [], isLoading: false }),
    useNtfyDefaults: () => ({ data: undefined }),
    useCreateNotificationSetting: mutation,
    useUpdateNotificationSetting: mutation,
    useDeleteNotificationSetting: mutation,
    useTestNotificationSetting: mutation,
    useCreateSchedule: mutation,
    useUpdateSchedule: mutation,
    useDeleteSchedule: mutation,
  }
})
vi.mock('@/lib/hooks/use-user', () => ({
  useUserProfile: () => ({ data: undefined }),
  useUserTimezone: () => 'UTC',
}))
vi.mock('@/lib/hooks/use-analytics', () => ({
  useAnalytics: () => ({ data: undefined, isLoading: false }),
}))
vi.mock('@/lib/hooks/use-weather', () => ({
  useWeather: () => ({ data: undefined, isLoading: false, isError: true }),
}))
vi.mock('@/lib/hooks/use-preferences', () => ({
  usePreferences: () => ({ data: undefined }),
}))
vi.mock('@/lib/hooks/use-outfits', () => ({
  usePendingOutfits: () => ({ data: undefined, isLoading: false }),
  useAcceptOutfit: () => ({ mutate: vi.fn() }),
  useRejectOutfit: () => ({ mutate: vi.fn() }),
}))
vi.mock('@/lib/hooks/use-family', () => ({
  useFamily: () => ({ data: null, isLoading: false }),
}))

const schedule: Schedule = {
  id: 's1',
  day_of_week: 0,
  notification_time: '07:00',
  occasion: 'casual',
  enabled: true,
  notify_day_before: false,
} as Schedule

function setup(enabled: boolean | undefined, schedules: Schedule[]) {
  vi.mocked(useScheduledOutfitsEnabled).mockReturnValue(enabled)
  vi.mocked(useSchedules).mockReturnValue({
    data: schedules,
    isLoading: false,
  } as unknown as ReturnType<typeof useSchedules>)
}

beforeEach(() => vi.clearAllMocks())

describe('notifications page schedules', () => {
  it('offers schedules when the server can send scheduled outfits', () => {
    setup(true, [schedule])
    render(<NotificationsPage />)

    expect(screen.getByText('schedule.title')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /schedule.addSchedule/ })).toBeInTheDocument()
    expect(screen.getAllByRole('switch')).toHaveLength(2)
    expect(screen.queryByText('schedule.aiOff')).not.toBeInTheDocument()
  })

  it.each([false, undefined])('hides the schedule section when there are no schedules (enabled=%s)', (enabled) => {
    setup(enabled, [])
    render(<NotificationsPage />)

    expect(screen.getByText('channels.title')).toBeInTheDocument()
    expect(screen.queryByText('schedule.title')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /schedule.addSchedule/ })).not.toBeInTheDocument()
  })

  it('explains existing schedules and only lets the user delete them when AI is off', () => {
    setup(false, [schedule])
    render(<NotificationsPage />)

    expect(screen.getByText('schedule.aiOff')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /schedule.addSchedule/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'schedule.deleteSchedule' })).toBeInTheDocument()
  })
})

describe('dashboard next scheduled card', () => {
  it.each([
    [true, true],
    [false, false],
    [undefined, false],
  ])('with scheduled outfits %s shows the card: %s', (enabled, shown) => {
    setup(enabled, [schedule])
    render(<DashboardPage />)

    if (shown) expect(screen.getByText('nextScheduled.title')).toBeInTheDocument()
    else expect(screen.queryByText('nextScheduled.title')).not.toBeInTheDocument()
  })
})

describe('dashboard with user channels switched off', () => {
  afterEach(() => vi.mocked(useUserNotificationChannelsEnabled).mockReturnValue(true))

  it.each([
    [true, true],
    [false, false],
    [undefined, false],
  ])('with user channels %s shows the notification cards: %s', (enabled, shown) => {
    setup(true, [schedule])
    vi.mocked(useUserNotificationChannelsEnabled).mockReturnValue(enabled)
    render(<DashboardPage />)

    expect(screen.queryAllByText('nextScheduled.title')).toHaveLength(shown ? 1 : 0)
    expect(screen.queryAllByText('notifications.title')).toHaveLength(shown ? 1 : 0)
    expect(screen.getByText('quickActions.title')).toBeInTheDocument()
  })
})
