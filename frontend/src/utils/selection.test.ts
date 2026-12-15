import { describe, expect, it } from 'vitest'
import { cursorMoveForCode, itemsBetween, moveCursorIndex, type NavItem } from './selection'

const items: NavItem[] = [
  { key: 'dir:a', kind: 'dir', id: 'a' },
  { key: 'file:1', kind: 'file', id: '1' },
  { key: 'file:2', kind: 'file', id: '2' },
  { key: 'file:3', kind: 'file', id: '3' },
  { key: 'file:4', kind: 'file', id: '4' },
]

describe('moveCursorIndex', () => {
  it('starts at the first item (or the last for End) when there is no cursor', () => {
    expect(moveCursorIndex(5, -1, 'down', 3)).toBe(0)
    expect(moveCursorIndex(5, -1, 'end', 3)).toBe(4)
    expect(moveCursorIndex(0, -1, 'down', 3)).toBe(-1)
  })

  it('moves by one horizontally and by a row vertically, clamped to the grid', () => {
    expect(moveCursorIndex(5, 1, 'right', 3)).toBe(2)
    expect(moveCursorIndex(5, 0, 'left', 3)).toBe(0)
    expect(moveCursorIndex(5, 4, 'right', 3)).toBe(4)
    expect(moveCursorIndex(5, 4, 'up', 3)).toBe(1)
    expect(moveCursorIndex(5, 1, 'up', 3)).toBe(0)
  })

  it('down from a row above a shorter last row lands on the last item', () => {
    // columns 3: row0 = 0..2, row1 = 3..4; from index 2 down -> 5 is past the end.
    expect(moveCursorIndex(5, 2, 'down', 3)).toBe(4)
    // already on the last row: stays.
    expect(moveCursorIndex(5, 4, 'down', 3)).toBe(4)
  })

  it('Home and End jump to the ends', () => {
    expect(moveCursorIndex(5, 2, 'home', 3)).toBe(0)
    expect(moveCursorIndex(5, 2, 'end', 3)).toBe(4)
  })
})

describe('itemsBetween', () => {
  it('returns folders and files in the range, in either direction', () => {
    expect(itemsBetween(items, 'file:1', 'file:3').map((item) => item.key)).toEqual(['file:1', 'file:2', 'file:3'])
    expect(itemsBetween(items, 'file:3', 'file:1').map((item) => item.key)).toEqual(['file:1', 'file:2', 'file:3'])
    expect(itemsBetween(items, 'dir:a', 'file:2').map((item) => item.key)).toEqual(['dir:a', 'file:1', 'file:2'])
  })

  it('is empty when an end is not in the grid', () => {
    expect(itemsBetween(items, 'file:1', 'file:9')).toEqual([])
  })
})

describe('cursorMoveForCode', () => {
  it('maps navigation keys only', () => {
    expect(cursorMoveForCode('ArrowUp')).toBe('up')
    expect(cursorMoveForCode('End')).toBe('end')
    expect(cursorMoveForCode('KeyA')).toBeNull()
  })
})
