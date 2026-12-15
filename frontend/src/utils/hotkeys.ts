// Single registry of the app's keyboard shortcuts, modelled on Total Commander
// / Double Commander / Windows Explorer (Esc closes, Del deletes, F5 refreshes,
// F7 makes a folder, Backspace goes up, Alt+Down opens folder history, ...).
//
// Matching uses `event.code` (the physical key), not `event.key`, so letter
// shortcuts keep working on a Russian keyboard layout (the "T" key types "е").
// The `label` is what tooltips show; it is deliberately the same in every UI
// language, like the keycaps themselves.

export type HotkeyId =
  | 'close'
  | 'prev'
  | 'next'
  | 'delete'
  | 'move'
  | 'info'
  | 'tags'
  | 'userTags'
  | 'seek10'
  | 'seek60'
  | 'search'
  | 'refresh'
  | 'createFolder'
  | 'parentFolder'
  | 'folderHistory'
  | 'quickFilter'
  | 'toggleTree'
  | 'jobs'
  | 'settings'

interface HotkeyDef {
  /** `KeyboardEvent.code` of the physical key. */
  code: string
  ctrl?: boolean
  alt?: boolean
  shift?: boolean
  /** Text shown in tooltips. */
  label: string
}

export const HOTKEYS: Record<HotkeyId, HotkeyDef> = {
  close: { code: 'Escape', label: 'Esc' },
  prev: { code: 'ArrowLeft', label: '←' },
  next: { code: 'ArrowRight', label: '→' },
  delete: { code: 'Delete', label: 'Del' },
  move: { code: 'F6', label: 'F6' },
  info: { code: 'Enter', alt: true, label: 'Alt+Enter' },
  tags: { code: 'KeyT', label: 'T' },
  userTags: { code: 'KeyU', label: 'U' },
  seek10: { code: 'ArrowRight', shift: true, label: 'Shift+→' },
  seek60: { code: 'ArrowRight', ctrl: true, label: 'Ctrl+→' },
  search: { code: 'KeyF', ctrl: true, label: 'Ctrl+F' },
  refresh: { code: 'F5', label: 'F5' },
  createFolder: { code: 'F7', label: 'F7' },
  parentFolder: { code: 'Backspace', label: 'Backspace' },
  folderHistory: { code: 'ArrowDown', alt: true, label: 'Alt+↓' },
  quickFilter: { code: 'KeyF', ctrl: true, shift: true, label: 'Ctrl+Shift+F' },
  toggleTree: { code: 'KeyB', ctrl: true, label: 'Ctrl+B' },
  jobs: { code: 'KeyJ', ctrl: true, label: 'Ctrl+J' },
  settings: { code: 'Comma', ctrl: true, label: 'Ctrl+,' },
}

/** True when the keydown is exactly this shortcut (modifiers must match exactly). */
export function matchesHotkey(event: KeyboardEvent, id: HotkeyId): boolean {
  const def = HOTKEYS[id]
  return (
    event.code === def.code &&
    event.ctrlKey === !!def.ctrl &&
    event.altKey === !!def.alt &&
    event.shiftKey === !!def.shift &&
    !event.metaKey
  )
}

/** Tooltip text: the description followed by the shortcut in brackets. */
export function withHotkey(text: string, id: HotkeyId): string {
  return `${text} (${HOTKEYS[id].label})`
}

/** Focus is in a field where plain keys (letters, Backspace, Del) are typing. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false
  }
  if (target.isContentEditable) {
    return true
  }
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) {
    return true
  }
  if (target instanceof HTMLInputElement) {
    // Buttons/checkboxes/ranges take no text; Del/Backspace there are not typing.
    return !['button', 'checkbox', 'radio', 'range', 'submit', 'reset', 'file', 'color'].includes(target.type)
  }
  return false
}

/** Some dialog (info panel, player, any `aria-modal`) is open on top of the library. */
export function modalCount(): number {
  return document.querySelectorAll('[aria-modal="true"]').length
}
