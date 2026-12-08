const LIST_KEYS: Record<string, string> = { '/outfits': 'outfits', '/pairings': 'pairings' }

export async function emptyApiGet(url: string): Promise<unknown> {
  const key = LIST_KEYS[url]
  if (!key) return []
  return { [key]: [], total: 0, page: 1, page_size: 20, has_more: false }
}
