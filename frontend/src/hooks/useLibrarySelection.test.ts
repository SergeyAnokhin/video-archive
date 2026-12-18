// @vitest-environment jsdom
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { NavItem } from '../utils/selection'
import { useLibrarySelection } from './useLibrarySelection'

const ITEMS: NavItem[] = [
  { key: 'dir:a', kind: 'dir', id: 'a' },
  { key: 'file:1', kind: 'file', id: '1' },
  { key: 'file:2', kind: 'file', id: '2' },
  { key: 'file:3', kind: 'file', id: '3' },
  { key: 'file:4', kind: 'file', id: '4' },
]

function setup(items = ITEMS) {
  return renderHook(({ list }) => useLibrarySelection(list), { initialProps: { list: items } })
}

describe('useLibrarySelection', () => {
  it('toggles single files and keeps the cursor on the last one', () => {
    const { result } = setup()
    act(() => result.current.toggleFile('2'))
    act(() => result.current.toggleFile('4'))
    expect(result.current.selectedFileIds).toEqual(['2', '4'])
    expect(result.current.cursorKey).toBe('file:4')
    act(() => result.current.toggleFile('2'))
    expect(result.current.selectedFileIds).toEqual(['4'])
  })

  it('Shift+click selects the range from the last toggled file', () => {
    const { result } = setup()
    act(() => result.current.toggleFile('1'))
    act(() => result.current.selectRangeTo('file:3'))
    expect(result.current.selectedFileIds).toEqual(['1', '2', '3'])
  })

  it('moving the cursor keeps the selection; Shift+move extends it from the anchor', () => {
    const { result } = setup()
    act(() => result.current.toggleFile('1'))
    act(() => result.current.moveCursor('right', 3, false))
    expect(result.current.cursorKey).toBe('file:2')
    expect(result.current.selectedFileIds).toEqual(['1'])

    act(() => result.current.moveCursor('right', 3, true))
    act(() => result.current.moveCursor('right', 3, true))
    // anchor is where the plain move left it (file 2): the range 2..4 is added
    // to what was already picked (file 1)
    expect(result.current.selectedFileIds).toEqual(['1', '2', '3', '4'])
    // shrinking the range drops only the range's own cards, never file 1
    act(() => result.current.moveCursor('left', 3, true))
    expect(result.current.selectedFileIds).toEqual(['1', '2', '3'])
  })

  it('Shift+click after Ctrl-picks keeps the earlier picks and fills the gap', () => {
    const items: NavItem[] = Array.from({ length: 10 }, (_, i) => ({ key: `file:${i}`, kind: 'file', id: `${i}` }))
    const { result } = setup(items)
    act(() => result.current.toggleFile('0'))
    act(() => result.current.toggleFile('1'))
    act(() => result.current.toggleFile('2'))
    act(() => result.current.selectRangeTo('file:7'))
    expect(result.current.selectedFileIds).toEqual(['0', '1', '2', '3', '4', '5', '6', '7'])
    // a second Shift+click re-aims the same range instead of stacking ranges
    act(() => result.current.selectRangeTo('file:4'))
    expect(result.current.selectedFileIds).toEqual(['0', '1', '2', '3', '4'])
  })

  it('Space toggles whatever card is under the cursor, folder or file', () => {
    const { result } = setup()
    act(() => result.current.moveCursor('home', 3, false))
    expect(result.current.cursorKey).toBe('dir:a')
    act(() => result.current.toggleCursor())
    expect(result.current.selectedDirPaths).toEqual(['a'])
    expect(result.current.selectedFileIds).toEqual([])
    act(() => result.current.moveCursor('right', 3, false))
    act(() => result.current.toggleCursor())
    expect(result.current.selectedFileIds).toEqual(['1'])
    expect(result.current.selectedDirPaths).toEqual(['a'])
  })

  it('a Shift range across the folder/file border selects both kinds', () => {
    const { result } = setup()
    act(() => result.current.toggleDir('a'))
    act(() => result.current.selectRangeTo('file:2'))
    expect(result.current.selectedDirPaths).toEqual(['a'])
    expect(result.current.selectedFileIds).toEqual(['1', '2'])
  })

  it('selectAll picks every folder and file; clear empties both', () => {
    const { result } = setup()
    act(() => result.current.selectAll())
    expect(result.current.selectedFileIds).toEqual(['1', '2', '3', '4'])
    expect(result.current.selectedDirPaths).toEqual(['a'])
    act(() => result.current.clear())
    expect(result.current.selectedFileIds).toEqual([])
    expect(result.current.selectedDirPaths).toEqual([])
  })

  it('forgets files that disappeared after a reload', () => {
    const { result, rerender } = setup()
    act(() => result.current.selectAll())
    act(() => result.current.setCursor('file:4'))
    rerender({ list: ITEMS.filter((item) => item.id !== '4' && item.id !== '2') })
    expect(result.current.selectedFileIds).toEqual(['1', '3'])
    expect(result.current.cursorKey).toBeNull()
  })
})
