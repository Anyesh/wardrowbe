import { describe, expect, it } from 'vitest'
import { packUnits, toUnits } from '@/lib/upload-units'

const key = (entry: string) => (entry.includes('-') ? entry.split('-')[0] : undefined)

describe('toUnits', () => {
  it('keeps entries with a key together and the others alone', () => {
    expect(toUnits(['x', 'g-1', 'y', 'g-2', 'h-1'], key)).toEqual([['x'], ['g-1', 'g-2'], ['y'], ['h-1']])
  })
})

describe('packUnits', () => {
  it('never splits a unit to fill a request', () => {
    const units = [['a'], ['g-1', 'g-2', 'g-3'], ['b'], ['c']]

    expect(packUnits(units, { maxFiles: 3 })).toEqual([['a'], ['g-1', 'g-2', 'g-3'], ['b', 'c']])
  })

  it('sends a unit over the limits alone', () => {
    const units = [['g-1', 'g-2', 'g-3'], ['a']]

    expect(packUnits(units, { maxFiles: 2 })).toEqual([['g-1', 'g-2', 'g-3'], ['a']])
    expect(packUnits(units, { maxFiles: 9, maxBytes: 10, sizeOf: () => 5 })).toEqual([['g-1', 'g-2', 'g-3'], ['a']])
  })

  it('has nothing to send for no units', () => {
    expect(packUnits([], { maxFiles: 3 })).toEqual([])
  })
})
