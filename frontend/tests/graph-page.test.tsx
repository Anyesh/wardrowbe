import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import React from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NextIntlClientProvider } from 'next-intl'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import GraphPage from '@/app/dashboard/graph/page'
import { Sidebar } from '@/components/sidebar'
import { MobileSidebar } from '@/components/mobile-sidebar'
import { scorePercent } from '@/components/graph/graph-looks'

vi.unmock('next-intl')
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { accessToken: 'token' }, status: 'authenticated' }),
}))

const catalog = (namespace: string) =>
  JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
const messages = {
  graph: catalog('graph'),
  nav: catalog('nav'),
  errors: catalog('errors'),
  constants: catalog('constants'),
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status })
}

// Routes the fetch mock by URL so each test only states the answers it cares about.
function mockApi(routes: Record<string, () => Response>) {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    const key = Object.keys(routes).find((route) => url.includes(route))
    return Promise.resolve(key ? routes[key]() : json({}, 404))
  }) as unknown as typeof fetch
}

function renderWith(node: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={messages}>
        {node}
      </NextIntlClientProvider>
    </QueryClientProvider>,
  )
}

const status = { enabled: true, eligible_items: 6, profiled_items: 5, edges: 9, engine_version: '1' }
const item = (id: string, type: string) => ({
  id,
  type,
  subtype: null,
  name: null,
  primary_color: 'white',
  thumbnail_url: null,
})

describe('scorePercent', () => {
  it('rounds and clamps to 0-100', () => {
    expect(scorePercent(0.846)).toBe(85)
    expect(scorePercent(1.4)).toBe(100)
    expect(scorePercent(-0.2)).toBe(0)
  })
})

describe('GraphPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('explains that the engine is off when the server says so', async () => {
    mockApi({ '/graph/status': () => json({ error_code: 'GRAPH_ENGINE_DISABLED' }, 503) })
    renderWith(<GraphPage />)
    expect(await screen.findByText('The graph engine is off')).toBeTruthy()
  })

  it('lists the looks with their score and translated reasons', async () => {
    mockApi({
      '/graph/status': () => json(status),
      '/graph/outfits': () =>
        json({
          pieces_in_graph: 3,
          outfits: [
            {
              silhouette: 'separates',
              score: 0.87,
              weakest_pair: ['a', 'b'],
              weakest_weight: 0.8,
              reasons: [
                { code: 'COLOR_NEUTRAL', score: 1 },
                { code: 'PATTERN_CLASH', score: 0.3 },
              ],
              items: [item('a', 'shirt'), item('b', 'jeans'), item('c', 'sneakers')],
            },
          ],
        }),
    })
    renderWith(<GraphPage />)
    expect(await screen.findByText('87% compatible')).toBeTruthy()
    expect(screen.getByText('Top, bottom and shoes')).toBeTruthy()
    expect(screen.getByText('Neutral base')).toBeTruthy()
    expect(screen.getByText('Patterns clash')).toBeTruthy()
  })

  it('shows the empty state when there are no looks', async () => {
    mockApi({
      '/graph/status': () => json(status),
      '/graph/outfits': () => json({ outfits: [], pieces_in_graph: 0 }),
    })
    renderWith(<GraphPage />)
    expect(await screen.findByText('No looks yet')).toBeTruthy()
  })
})

describe.each([
  ['desktop sidebar', () => <Sidebar />],
  ['mobile sidebar', () => <MobileSidebar open onClose={() => {}} />],
])('graph entry in the %s', (_, nav) => {
  const hrefs = () => screen.getAllByRole('link').map((link) => link.getAttribute('href'))
  const features = (extra: Record<string, unknown>) => () =>
    json({ background_removal: false, max_upload_size_mb: 20, ...extra })

  it('appears when the server enables the engine', async () => {
    mockApi({ '/health/features': features({ graph_engine: true }) })
    renderWith(nav())
    await waitFor(() => expect(hrefs()).toContain('/dashboard/graph'))
  })

  it.each([
    ['turns it off', { graph_engine: false }],
    ['does not send the flag', {}],
  ])('is hidden when the server %s', async (_case, extra) => {
    mockApi({ '/health/features': features(extra) })
    renderWith(nav())
    await waitFor(() => expect(global.fetch).toHaveBeenCalled())
    await waitFor(() => expect(hrefs()).toContain('/dashboard/outfits'))
    expect(hrefs()).not.toContain('/dashboard/graph')
  })
})
