import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { NextIntlClientProvider } from 'next-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { OutfitPreviewDialog, type OutfitPreview } from '@/components/outfit-preview-dialog';
import { api } from '@/lib/api';

vi.unmock('next-intl');
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}));
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

function catalog(namespace: string) {
  return JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'));
}
const preview = catalog('suggest').outfitPreview;

const OLD = {
  image_url: '/api/v1/images/u1/old.jpg?s=1',
  thumbnail_url: '/api/v1/images/u1/old_thumb.jpg?s=1',
};
const NEW = {
  image_url: '/api/v1/images/u1/new.jpg?s=2',
  thumbnail_url: '/api/v1/images/u1/new_thumb.jpg?s=2',
};

const outfit = {
  id: 'o1',
  occasion: 'casual',
  scheduled_for: null,
  reasoning: null,
  highlights: [],
  style_notes: null,
  family_ratings: [],
  family_rating_average: null,
  family_rating_count: 0,
  items: [
    { id: 'i1', type: 'shirt', name: 'Shirt', primary_color: 'navy', ...OLD },
    {
      id: 'i2',
      type: 'pants',
      name: 'Pants',
      primary_color: 'black',
      image_url: '/p.jpg',
      thumbnail_url: '/p_t.jpg',
    },
  ],
} as unknown as OutfitPreview;

function decoded(src: string | null) {
  const value = src ?? '';
  return value.startsWith('/_next/image') ? new URL(value, 'http://local').searchParams.get('url') : value;
}

function renderPreview() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const messages = Object.fromEntries(['suggest', 'constants', 'common', 'errors'].map((ns) => [ns, catalog(ns)]));
  render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={messages} onError={() => {}}>
        <OutfitPreviewDialog outfit={outfit} open onClose={() => {}} />
      </NextIntlClientProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(api.get).mockReset();
  vi.mocked(api.get).mockResolvedValue(null);
  vi.mocked(api.post).mockReset();
  vi.mocked(api.post).mockResolvedValue({ id: 'i1', type: 'shirt', ...NEW });
});

describe('rotating an item in the outfit preview', () => {
  it('shows the rotated photo at the new URL the server returned', async () => {
    renderPreview();
    const photos = () => screen.getAllByAltText('Shirt').map((img) => decoded(img.getAttribute('src')));
    expect(photos()).toEqual(expect.arrayContaining([OLD.image_url, OLD.thumbnail_url]));

    fireEvent.click(screen.getByTitle(preview.rotateRight));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(preview.imageRotated));

    expect(photos()).toEqual(expect.arrayContaining([NEW.image_url, NEW.thumbnail_url]));
    expect(photos()).not.toEqual(expect.arrayContaining([OLD.image_url]));
    expect(photos()).not.toEqual(expect.arrayContaining([OLD.thumbnail_url]));
  });
});
