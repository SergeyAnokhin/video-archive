import { beforeEach, describe, expect, it } from 'vitest'
import {
  getMoveMenuRecents,
  getRecentFolderVisits,
  getRecentFolders,
  recordFolderVisit,
  recordMoveMenuPick,
  recordRecentFolder,
} from './recentFolders'

// No jsdom in this project's vitest setup (see format.test.ts/eta.test.ts --
// pure-function tests only): a minimal in-memory localStorage stub is enough
// to exercise this module's actual read/write logic without adding a
// browser-DOM test dependency for one file.
class FakeStorage {
  private store = new Map<string, string>()
  getItem(key: string) {
    return this.store.has(key) ? this.store.get(key)! : null
  }
  setItem(key: string, value: string) {
    this.store.set(key, value)
  }
  clear() {
    this.store.clear()
  }
}

;(globalThis as unknown as { window: { localStorage: FakeStorage } }).window = { localStorage: new FakeStorage() }

beforeEach(() => {
  window.localStorage.clear()
})

describe('recordRecentFolder / getRecentFolders', () => {
  it('starts empty', () => {
    expect(getRecentFolders()).toEqual([])
  })

  it('prepends the most recently viewed folder', () => {
    recordRecentFolder('a')
    recordRecentFolder('b')
    expect(getRecentFolders()).toEqual(['b', 'a'])
  })

  it('does not record the same folder twice in a row', () => {
    recordRecentFolder('a')
    recordRecentFolder('a')
    recordRecentFolder('a')
    expect(getRecentFolders()).toEqual(['a'])
  })

  it('dedupes a folder used again, moving it back to the front', () => {
    recordRecentFolder('a')
    recordRecentFolder('b')
    recordRecentFolder('a')
    expect(getRecentFolders()).toEqual(['a', 'b'])
  })

  it('caps the list at 10 entries', () => {
    for (let i = 0; i < 15; i++) {
      recordRecentFolder(`folder-${i}`)
    }
    const result = getRecentFolders()
    expect(result).toHaveLength(10)
    expect(result[0]).toBe('folder-14')
  })
})

describe('recordMoveMenuPick / getMoveMenuRecents', () => {
  it('starts empty for any parent', () => {
    expect(getMoveMenuRecents('cats')).toEqual([])
  })

  it('keeps picks per parent folder, most recent first and deduped', () => {
    recordMoveMenuPick('cats', 'cats/a')
    recordMoveMenuPick('cats', 'cats/b')
    recordMoveMenuPick('cats', 'cats/a')
    recordMoveMenuPick('other', 'other/x')
    expect(getMoveMenuRecents('cats')).toEqual(['cats/a', 'cats/b'])
    expect(getMoveMenuRecents('other')).toEqual(['other/x'])
  })

  it('caps each parent at the recent limit', () => {
    for (let i = 0; i < 6; i++) {
      recordMoveMenuPick('cats', `cats/${i}`)
    }
    expect(getMoveMenuRecents('cats')).toEqual(['cats/5', 'cats/4', 'cats/3'])
  })
})

describe('recordFolderVisit / getRecentFolderVisits', () => {
  it('starts empty', () => {
    expect(getRecentFolderVisits()).toEqual([])
  })

  it('prepends the most recently visited folder', () => {
    recordFolderVisit('a')
    recordFolderVisit('b')
    expect(getRecentFolderVisits()).toEqual(['b', 'a'])
  })

  it('dedupes a re-visited folder, moving it back to the front', () => {
    recordFolderVisit('a')
    recordFolderVisit('b')
    recordFolderVisit('a')
    expect(getRecentFolderVisits()).toEqual(['a', 'b'])
  })

  it('caps the list at 10 entries', () => {
    for (let i = 0; i < 15; i++) {
      recordFolderVisit(`folder-${i}`)
    }
    const result = getRecentFolderVisits()
    expect(result).toHaveLength(10)
    expect(result[0]).toBe('folder-14')
  })
})
