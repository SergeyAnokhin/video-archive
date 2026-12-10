import { beforeEach, describe, expect, it } from 'vitest'
import { loadTuneSettings, saveTuneSettings } from './tuneSettings'

// Same in-memory localStorage stub as recentTags.test.ts.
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

describe('tune settings', () => {
  it('starts empty so the built-in defaults apply', () => {
    expect(loadTuneSettings()).toEqual({})
  })

  it('remembers saved values and merges later patches', () => {
    saveTuneSettings({ sweepMin: '22', sweepMax: '30' })
    saveTuneSettings({ sweepMax: '32', clipStart: '45', sweepDimensions: [480, 720] })
    expect(loadTuneSettings()).toEqual({
      sweepMin: '22',
      sweepMax: '32',
      clipStart: '45',
      sweepDimensions: [480, 720],
    })
  })

  it('drops fields of the wrong type and survives corrupt JSON', () => {
    window.localStorage.setItem(
      'video-archive:tune-settings',
      JSON.stringify({ sweepMin: 22, clipLength: '15', sweepCodecs: ['h265', 3], sweepDimensions: [480, 'x'] }),
    )
    expect(loadTuneSettings()).toEqual({ clipLength: '15', sweepCodecs: ['h265'], sweepDimensions: [480] })
    window.localStorage.setItem('video-archive:tune-settings', '{broken')
    expect(loadTuneSettings()).toEqual({})
  })
})
