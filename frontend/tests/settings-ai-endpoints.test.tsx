import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SettingsPage from '@/app/dashboard/settings/page'
import { useAiUiEnabled, useUserAiEndpointsEnabled } from '@/lib/hooks/use-features'

const save = vi.hoisted(() => vi.fn())
const preferences = vi.hoisted(() => ({
  color_favorites: [],
  color_avoid: [],
  avoid_repeat_days: 11,
  ai_endpoints: [
    {
      id: 'ep1',
      name: 'Home server',
      url: 'http://home.lan/v1',
      vision_model: 'v',
      text_model: 't',
      enabled: true,
      has_api_key: false,
    },
  ],
}))

vi.mock('@/components/calendar/calendar-card', () => ({ CalendarCard: () => null }))
vi.mock('@/lib/hooks/use-features', () => ({
  useAiUiEnabled: vi.fn(),
  useUserAiEndpointsEnabled: vi.fn(),
}))
vi.mock('@/lib/hooks/use-preferences', () => ({
  usePreferences: () => ({ data: preferences, isLoading: false }),
  useUpdatePreferences: () => ({ mutateAsync: save, isPending: false }),
  useResetPreferences: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useTestAIEndpoint: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/lib/hooks/use-user', () => ({
  useUserProfile: () => ({ data: undefined, isLoading: false }),
  useUpdateUserProfile: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))

function setup(aiUi: boolean | undefined, userEndpoints: boolean | undefined) {
  vi.mocked(useAiUiEnabled).mockReturnValue(aiUi)
  vi.mocked(useUserAiEndpointsEnabled).mockReturnValue(userEndpoints)
  return render(<SettingsPage />)
}

function changeAnotherPreference() {
  fireEvent.change(screen.getByDisplayValue('11'), { target: { value: '12' } })
}

function saveAll() {
  fireEvent.click(screen.getAllByRole('button', { name: /save/i })[0])
}

beforeEach(() => {
  vi.clearAllMocks()
  save.mockResolvedValue(preferences)
})

describe('AI endpoints in settings', () => {
  it.each([
    [true, true, true],
    [true, false, false],
    [true, undefined, false],
    [false, true, false],
  ])('with AI UI %s and user endpoints %s shows the card: %s', (aiUi, userEndpoints, shown) => {
    setup(aiUi, userEndpoints)
    expect(screen.queryAllByText('aiEndpoints.title')).toHaveLength(shown ? 1 : 0)
  })

  it('leaves the endpoints out of a save that did not touch them', async () => {
    setup(true, true)
    changeAnotherPreference()
    saveAll()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ avoid_repeat_days: 12 })
    expect(save.mock.calls[0][0]).not.toHaveProperty('ai_endpoints')
  })

  it('sends the endpoints when they were edited', async () => {
    setup(true, true)
    fireEvent.click(screen.getByRole('button', { name: 'aiEndpoints.addEndpoint' }))
    saveAll()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0].ai_endpoints).toHaveLength(2)
  })

  it('still saves the rest when endpoints are switched off after an unsaved edit', async () => {
    const view = setup(true, true)
    fireEvent.click(screen.getByRole('button', { name: 'aiEndpoints.addEndpoint' }))
    changeAnotherPreference()
    vi.mocked(useUserAiEndpointsEnabled).mockReturnValue(false)
    view.rerender(<SettingsPage />)
    saveAll()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ avoid_repeat_days: 12 })
    expect(save.mock.calls[0][0]).not.toHaveProperty('ai_endpoints')
  })
})
