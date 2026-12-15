// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { HOTKEYS, hasPrimaryKeyboard, isTypingTarget, matchesHotkey, withHotkey, type HotkeyId } from './hotkeys'

function key(code: string, mods: Partial<KeyboardEventInit> = {}): KeyboardEvent {
  return new KeyboardEvent('keydown', { code, ...mods })
}

describe('matchesHotkey', () => {
  it('matches by physical key, so a Russian layout still works', () => {
    // The T key on a Russian layout produces key "е" but code stays KeyT.
    expect(matchesHotkey(new KeyboardEvent('keydown', { code: 'KeyT', key: 'е' }), 'tags')).toBe(true)
  })

  it('follows the typed character on a French AZERTY keyboard', () => {
    // AZERTY: the key labelled A sits where QWERTY has Q; "," sits where M is.
    const azertyA = new KeyboardEvent('keydown', { code: 'KeyQ', key: 'a', ctrlKey: true })
    const azertyComma = new KeyboardEvent('keydown', { code: 'KeyM', key: ',', ctrlKey: true })
    const azertyQ = new KeyboardEvent('keydown', { code: 'KeyA', key: 'q', ctrlKey: true })
    expect(matchesHotkey(azertyA, 'selectAll')).toBe(true)
    expect(matchesHotkey(azertyComma, 'settings')).toBe(true)
    expect(matchesHotkey(azertyQ, 'selectAll')).toBe(false)
    // the key labelled M on AZERTY (physical ";") is the player's mode toggle
    expect(matchesHotkey(new KeyboardEvent('keydown', { code: 'Semicolon', key: 'm' }), 'toggleMode')).toBe(true)
  })

  it('requires the exact modifier set', () => {
    expect(matchesHotkey(key('ArrowRight'), 'next')).toBe(true)
    expect(matchesHotkey(key('ArrowRight', { shiftKey: true }), 'next')).toBe(false)
    expect(matchesHotkey(key('ArrowRight', { shiftKey: true }), 'seek10')).toBe(true)
    expect(matchesHotkey(key('ArrowRight', { ctrlKey: true }), 'seek60')).toBe(true)
    expect(matchesHotkey(key('KeyF', { ctrlKey: true }), 'search')).toBe(true)
    expect(matchesHotkey(key('KeyF', { ctrlKey: true, shiftKey: true }), 'search')).toBe(false)
    expect(matchesHotkey(key('KeyF', { ctrlKey: true, shiftKey: true }), 'quickFilter')).toBe(true)
    expect(matchesHotkey(key('Enter', { altKey: true }), 'info')).toBe(true)
    expect(matchesHotkey(key('Enter'), 'info')).toBe(false)
  })

  it('ignores the Meta key', () => {
    expect(matchesHotkey(key('Delete', { metaKey: true }), 'delete')).toBe(false)
  })

  it('gives every shortcut a distinct key combination', () => {
    const seen = new Map<string, HotkeyId>()
    for (const [id, def] of Object.entries(HOTKEYS) as [HotkeyId, (typeof HOTKEYS)[HotkeyId]][]) {
      const combo = `${def.char ?? def.code}|${!!def.ctrl}|${!!def.alt}|${!!def.shift}`
      expect(seen.get(combo), `${id} clashes with ${seen.get(combo)}`).toBeUndefined()
      seen.set(combo, id)
    }
  })
})

describe('withHotkey', () => {
  it('appends the shortcut in brackets', () => {
    expect(withHotkey('Delete file', 'delete')).toBe('Delete file (Del)')
    expect(withHotkey('Search', 'search')).toBe('Search (Ctrl+F)')
  })
})

describe('isTypingTarget', () => {
  it('is true for text fields and false for buttons and plain elements', () => {
    const text = document.createElement('input')
    text.type = 'text'
    const checkbox = document.createElement('input')
    checkbox.type = 'checkbox'
    expect(isTypingTarget(text)).toBe(true)
    expect(isTypingTarget(document.createElement('textarea'))).toBe(true)
    expect(isTypingTarget(document.createElement('select'))).toBe(true)
    expect(isTypingTarget(checkbox)).toBe(false)
    expect(isTypingTarget(document.createElement('button'))).toBe(false)
    expect(isTypingTarget(document.body)).toBe(false)
    expect(isTypingTarget(null)).toBe(false)
  })
})

describe('hasPrimaryKeyboard', () => {
  it('is true for a mouse/trackpad device and false on a touch phone', () => {
    let fine = true
    const original = window.matchMedia
    try {
      window.matchMedia = ((query: string) => ({ matches: query.includes('hover: hover') && fine })) as typeof window.matchMedia
      fine = true
      expect(hasPrimaryKeyboard()).toBe(true)
      fine = false
      expect(hasPrimaryKeyboard()).toBe(false)
    } finally {
      window.matchMedia = original
    }
  })
})
