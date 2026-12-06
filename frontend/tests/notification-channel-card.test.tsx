import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { describe, expect, it, vi } from 'vitest'
import { ChannelCard } from '@/components/notifications/channel-card'
import type { NotificationSettings } from '@/lib/hooks/use-notifications'
import { SUPPORTED_LOCALES } from '@/lib/i18n/locales'

// tests/setup.ts stubs next-intl globally; this test checks the real catalog labels.
vi.unmock('next-intl')

function renderCard(locale: string, setting: NotificationSettings) {
  const notifications = JSON.parse(
    readFileSync(resolve(__dirname, '..', 'messages', locale, 'notifications.json'), 'utf8'),
  )
  return render(
    <NextIntlClientProvider locale={locale} messages={{ notifications }}>
      <ChannelCard
        setting={setting}
        onTest={() => {}}
        onToggle={() => {}}
        onDelete={() => {}}
        testing={false}
      />
    </NextIntlClientProvider>,
  )
}

const expoSetting: NotificationSettings = {
  id: 'expo-1',
  user_id: 'user-1',
  channel: 'expo_push',
  enabled: true,
  priority: 0,
  config: { push_token: 'ExponentPushToken[abc]' },
  created_at: '2026-10-05T00:00:00Z',
  updated_at: '2026-10-05T00:00:00Z',
  config_error: null,
}

const rejectedEmailSetting: NotificationSettings = {
  ...expoSetting,
  id: 'email-1',
  channel: 'email',
  config: { address: 'a..b@example.com' },
  config_error: 'Value error, An email address cannot have two periods in a row.',
}

const telegramSetting: NotificationSettings = {
  ...expoSetting,
  id: 'telegram-1',
  channel: 'telegram',
  config: { bot_token: '123456789:secret-bot-token-value-abcdefghij', chat_id: '42' },
}

describe('ChannelCard', () => {
  it('shows the Telegram chat but never the bot token', () => {
    const { container } = renderCard('en', telegramSetting)
    expect(screen.getByText('Telegram')).toBeInTheDocument()
    expect(screen.getByText('Chat 42')).toBeInTheDocument()
    expect(container.textContent).not.toContain('secret-bot-token')
  })

  it('renders a channel registered by the mobile app', () => {
    renderCard('en', expoSetting)
    expect(screen.getByText('Mobile App Push')).toBeInTheDocument()
    expect(screen.getByText('Registered from the mobile app')).toBeInTheDocument()
    expect(screen.queryByText('ExponentPushToken[abc]')).not.toBeInTheDocument()
  })

  it.each([
    ['a valid channel', expoSetting, []],
    ['a channel this version rejects', rejectedEmailSetting, ['Invalid settings', 'These settings are no longer accepted, so nothing is sent through this channel. Delete it and add it again.']],
  ] as const)('flags %s', (_case, setting, shown) => {
    const { container } = renderCard('en', setting)
    for (const text of shown) expect(screen.getByText(text)).toBeInTheDocument()
    expect(container.textContent?.includes('Invalid settings')).toBe(shown.length > 0)
  })

  it.each(SUPPORTED_LOCALES.flatMap((locale) => [[locale, expoSetting], [locale, rejectedEmailSetting], [locale, telegramSetting]] as const))(
    'labels every card text in %s',
    (locale, setting) => {
      const { container } = renderCard(locale, setting)
      expect(container.textContent).not.toMatch(/notifications\.channels/)
    },
  )
})
