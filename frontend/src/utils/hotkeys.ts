// Single registry of the app's keyboard shortcuts, modelled on Total Commander
// / Double Commander / Windows Explorer (Esc closes, Del deletes, F5 refreshes,
// F7 makes a folder, Backspace goes up, Alt+Down opens folder history, ...).
//
// Layout independence: a shortcut with a `char` (a letter or punctuation) is
// matched by the character the key types when that is a plain ASCII one --
// so on a French AZERTY keyboard "Ctrl+A" is the key labelled A (physical Q)
// and "Ctrl+," the key labelled "," (physical M) -- and by the physical key
// (`event.code`) when the active layout types something else, e.g. Cyrillic.
// Keys without a `char` (Esc, F-keys, arrows, Del, Enter...) match by code.
// The `label` is what tooltips show; it is the same in every UI language,
// like the keycaps themselves.

export type HotkeyId =
  | 'close'
  | 'prev'
  | 'next'
  | 'delete'
  | 'move'
  | 'selectToggle'
  | 'selectAll'
  | 'info'
  | 'open'
  | 'tags'
  | 'aiTags'
  | 'quickAiTag'
  | 'userTags'
  | 'toggleMode'
  | 'seek10'
  | 'seek60'
  | 'search'
  | 'refresh'
  | 'createFolder'
  | 'parentFolder'
  | 'rootFolder'
  | 'folderHistory'
  | 'quickFilter'
  | 'sort'
  | 'convertFolder'
  | 'previewFolder'
  | 'tagFolder'
  | 'moreActions'
  | 'toggleTree'
  | 'togglePreviews'
  | 'mediaFit'
  | 'cycleTheme'
  | 'leftovers'
  | 'jobs'
  | 'settings'
  | 'previewFile'
  | 'convertFile'
  | 'tuneFile'
  | 'similar'
  | 'duplicates'
  | 'largestFiles'
  | 'trashLeft'
  | 'trashRight'
  | 'notDuplicate'

interface HotkeyDef {
  /** `KeyboardEvent.code` of the physical key (used for non-character keys and non-Latin layouts). */
  code: string
  /** Lower-case character the key types on a Latin layout, for letter/punctuation shortcuts. */
  char?: string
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
  selectToggle: { code: 'Space', label: 'Space' },
  selectAll: { code: 'KeyA', char: 'a', ctrl: true, label: 'Ctrl+A' },
  info: { code: 'Enter', alt: true, label: 'Alt+Enter' },
  open: { code: 'Enter', label: 'Enter' },
  tags: { code: 'KeyT', char: 't', label: 'T' },
  aiTags: { code: 'KeyA', char: 'a', label: 'A' },
  // Same action as `aiTags` inside the player/viewer, but also fires while the
  // tag popover's text field has focus (plain A would type a letter there).
  quickAiTag: { code: 'KeyA', char: 'a', alt: true, label: 'Alt+A' },
  userTags: { code: 'KeyU', char: 'u', label: 'U' },
  toggleMode: { code: 'KeyM', char: 'm', label: 'M' },
  seek10: { code: 'ArrowRight', shift: true, label: 'Shift+→' },
  seek60: { code: 'ArrowRight', ctrl: true, label: 'Ctrl+→' },
  search: { code: 'KeyF', char: 'f', ctrl: true, label: 'Ctrl+F' },
  refresh: { code: 'F5', label: 'F5' },
  createFolder: { code: 'F7', label: 'F7' },
  parentFolder: { code: 'Backspace', label: 'Backspace' },
  rootFolder: { code: 'Home', ctrl: true, label: 'Ctrl+Home' },
  folderHistory: { code: 'ArrowDown', alt: true, label: 'Alt+↓' },
  quickFilter: { code: 'KeyF', char: 'f', ctrl: true, shift: true, label: 'Ctrl+Shift+F' },
  sort: { code: 'KeyS', char: 's', label: 'S' },
  convertFolder: { code: 'KeyC', char: 'c', shift: true, label: 'Shift+C' },
  previewFolder: { code: 'KeyP', char: 'p', shift: true, label: 'Shift+P' },
  tagFolder: { code: 'KeyT', char: 't', shift: true, label: 'Shift+T' },
  moreActions: { code: 'F10', label: 'F10' },
  toggleTree: { code: 'KeyB', char: 'b', ctrl: true, label: 'Ctrl+B' },
  togglePreviews: { code: 'KeyH', char: 'h', label: 'H' },
  mediaFit: { code: 'KeyF', char: 'f', label: 'F' },
  cycleTheme: { code: 'KeyL', char: 'l', label: 'L' },
  leftovers: { code: 'KeyE', char: 'e', shift: true, label: 'Shift+E' },
  jobs: { code: 'KeyJ', char: 'j', ctrl: true, label: 'Ctrl+J' },
  settings: { code: 'Comma', char: ',', ctrl: true, label: 'Ctrl+,' },
  previewFile: { code: 'KeyP', char: 'p', label: 'P' },
  convertFile: { code: 'KeyC', char: 'c', label: 'C' },
  tuneFile: { code: 'KeyE', char: 'e', label: 'E' },
  similar: { code: 'KeyD', char: 'd', label: 'D' },
  duplicates: { code: 'KeyD', char: 'd', shift: true, label: 'Shift+D' },
  largestFiles: { code: 'KeyL', char: 'l', shift: true, label: 'Shift+L' },
  trashLeft: { code: 'ArrowLeft', ctrl: true, shift: true, label: 'Ctrl+Shift+←' },
  trashRight: { code: 'ArrowRight', ctrl: true, shift: true, label: 'Ctrl+Shift+→' },
  notDuplicate: { code: 'KeyN', char: 'n', label: 'N' },
}

const PLAIN_ASCII = /^[\x20-\x7e]$/

function keyMatches(event: KeyboardEvent, def: HotkeyDef): boolean {
  if (def.char !== undefined && PLAIN_ASCII.test(event.key)) {
    return event.key.toLowerCase() === def.char
  }
  return event.code === def.code
}

/** True when the keydown is exactly this shortcut (modifiers must match exactly). */
export function matchesHotkey(event: KeyboardEvent, id: HotkeyId): boolean {
  const def = HOTKEYS[id]
  return (
    keyMatches(event, def) &&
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

/**
 * A mouse/trackpad (and so, in practice, a real keyboard) is the main input.
 * False on phones and tablets, where focusing a text field pops up the screen
 * keyboard -- popovers must not do that on their own there. Without
 * `matchMedia` (tests) it counts as a desktop.
 */
export function hasPrimaryKeyboard(): boolean {
  return typeof window.matchMedia !== 'function' || window.matchMedia('(hover: hover) and (pointer: fine)').matches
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
