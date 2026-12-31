import { describe, expect, it } from 'vitest'
import {
  addPhotos,
  applySuggestion,
  canMerge,
  canSeparate,
  canSetMain,
  mergedSize,
  mergePhotos,
  removePhotos,
  separatePhotos,
  setMainPhoto,
} from '@/lib/photo-groups'

const ids = (...values: string[]) => new Set(values)

describe('photo groups', () => {
  it('adds each new photo as an item of its own', () => {
    expect(addPhotos([['a', 'b']], ['c', 'd'])).toEqual([['a', 'b'], ['c'], ['d']])
  })

  it('merges the whole items the selected photos belong to, in place of the first', () => {
    const groups = [['x'], ['a', 'b'], ['y'], ['c', 'd']]

    expect(mergePhotos(groups, ids('d', 'b'))).toEqual([['x'], ['a', 'b', 'c', 'd'], ['y']])
    expect(mergedSize(groups, ids('d', 'b'))).toBe(4)
  })

  it('refuses a merge past five photos and one within a single item', () => {
    const groups = [['a', 'b', 'c'], ['d', 'e', 'f']]

    expect(canMerge(groups, ids('a', 'd'))).toBe(false)
    expect(mergePhotos(groups, ids('a', 'd'))).toBe(groups)
    expect(canMerge(groups, ids('a', 'b'))).toBe(false)
  })

  it('separates only the selected photos', () => {
    expect(separatePhotos([['a', 'b', 'c'], ['d']], ids('a', 'c'))).toEqual([['b'], ['a'], ['c'], ['d']])
    expect(separatePhotos([['a', 'b']], ids('a', 'b'))).toEqual([['a'], ['b']])
    expect(canSeparate([['a', 'b'], ['c']], ids('c'))).toBe(false)
  })

  it('moves one photo to the front of its item', () => {
    const groups = [['a', 'b', 'c'], ['d']]

    expect(setMainPhoto(groups, 'c')).toEqual([['c', 'a', 'b'], ['d']])
    expect(canSetMain(groups, ids('c'))).toBe(true)
    expect(canSetMain(groups, ids('a'))).toBe(false)
    expect(canSetMain(groups, ids('d'))).toBe(false)
    expect(canSetMain(groups, ids('b', 'c'))).toBe(false)
  })

  it('drops an item with its last photo', () => {
    expect(removePhotos([['a', 'b'], ['c']], ids('a', 'c'))).toEqual([['b']])
  })

  describe('applying a suggestion', () => {
    it('groups the photos still there and leaves unseen ones where they were', () => {
      const groups = [['a'], ['c'], ['new1', 'new2']]

      expect(applySuggestion(groups, [['a', 'gone', 'c'], ['gone2']])).toEqual([['a', 'c'], ['new1', 'new2']])
    })

    it('puts the suggested main photo first', () => {
      expect(applySuggestion([['label'], ['x'], ['front']], [['front', 'label'], ['x']])).toEqual([
        ['front', 'label'],
        ['x'],
      ])
    })

    it('never takes apart an item made by hand', () => {
      const groups = [['a', 'b'], ['c']]

      expect(applySuggestion(groups, [['a'], ['b'], ['c']])).toBe(groups)
      expect(applySuggestion(groups, [['b', 'c'], ['a']])).toEqual([['a', 'b', 'c']])
    })

    it('leaves two items made by hand apart, and a full one as it is', () => {
      const apart = [['a', 'b'], ['c', 'd'], ['e']]
      const full = [['a', 'b', 'c', 'd', 'e'], ['f']]

      expect(applySuggestion(apart, [['a', 'c', 'e']])).toBe(apart)
      expect(applySuggestion(full, [['a', 'f']])).toBe(full)
    })
  })
})
