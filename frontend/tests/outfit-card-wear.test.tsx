import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { describe, expect, it, vi } from 'vitest'
import { OutfitCard } from '@/components/outfits/outfit-card'
import type { Outfit } from '@/lib/hooks/use-outfits'

vi.unmock('next-intl')
vi.mock('@/lib/hooks/use-user', () => ({ useUserToday: () => () => '2026-10-10' }))

const messages = Object.fromEntries(
  ['outfits', 'constants'].map((ns) => [
    ns,
    JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${ns}.json`), 'utf8')),
  ]),
)

function outfit(overrides: Partial<Outfit>): Outfit {
  return {
    id: 'o1',
    occasion: 'casual',
    scheduled_for: null,
    status: 'pending',
    name: 'Look',
    replaces_outfit_id: null,
    cloned_from_outfit_id: null,
    source: 'manual',
    reasoning: null,
    style_notes: null,
    season: null,
    formality: null,
    palette: null,
    notes: null,
    highlights: null,
    weather: null,
    items: [],
    feedback: null,
    family_ratings: null,
    family_rating_average: null,
    family_rating_count: null,
    is_starter_suggestion: false,
    created_at: '2026-10-01T00:00:00Z',
    ...overrides,
  }
}

function renderCard(value: Outfit) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <NextIntlClientProvider locale="en" messages={messages}>
        <OutfitCard outfit={value} />
      </NextIntlClientProvider>
    </QueryClientProvider>,
  )
}

describe('outfit card wear summary', () => {
  it('shows how often a lookbook look was worn and when last', () => {
    renderCard(outfit({ wear_count: 3, last_worn_at: '2026-10-05' }))

    expect(screen.getByText(/^Worn 3 times, last /)).toHaveTextContent('Oct 5')
  })

  it('says a lookbook look was worn once', () => {
    renderCard(outfit({ wear_count: 1, last_worn_at: '2026-10-05' }))

    expect(screen.getByText(/^Worn once, last /)).toBeInTheDocument()
  })

  it('marks a lookbook look that was never worn', () => {
    renderCard(outfit({ wear_count: 0, last_worn_at: null }))

    expect(screen.getByText('Not worn yet')).toBeInTheDocument()
  })

  it('keeps the date on a dated outfit', () => {
    renderCard(outfit({ scheduled_for: '2026-10-09', wear_count: 1, last_worn_at: '2026-10-09' }))

    expect(screen.getByText('yesterday')).toBeInTheDocument()
    expect(screen.queryByText(/^Worn /)).not.toBeInTheDocument()
  })
})
