// The Tune window's last-used sweep inputs (axis, CRF min/max/step, ticked
// codecs and dimensions, the two preset picks, fragment start/length). Stored
// device-locally and offered as the defaults next time the window opens.
// Everything is validated on load -- a hand-edited or stale entry just falls
// back to the built-in default for that field.

const STORAGE_KEY = 'video-archive:tune-settings'

export interface TuneSettings {
  sweepParameter: string
  sweepMin: string
  sweepMax: string
  sweepStep: string
  sweepCodecs: string[]
  sweepDimensions: number[]
  sweepPresetA: string
  sweepPresetB: string
  clipStart: string
  clipLength: string
}

const STRING_KEYS = [
  'sweepParameter',
  'sweepMin',
  'sweepMax',
  'sweepStep',
  'sweepPresetA',
  'sweepPresetB',
  'clipStart',
  'clipLength',
] as const

export function loadTuneSettings(): Partial<TuneSettings> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? '{}')
    if (typeof parsed !== 'object' || parsed === null) {
      return {}
    }
    const raw = parsed as Record<string, unknown>
    const result: Partial<TuneSettings> = {}
    for (const key of STRING_KEYS) {
      if (typeof raw[key] === 'string') {
        result[key] = raw[key]
      }
    }
    if (Array.isArray(raw.sweepCodecs)) {
      result.sweepCodecs = raw.sweepCodecs.filter((value): value is string => typeof value === 'string')
    }
    if (Array.isArray(raw.sweepDimensions)) {
      result.sweepDimensions = raw.sweepDimensions.filter(
        (value): value is number => typeof value === 'number' && Number.isFinite(value),
      )
    }
    return result
  } catch {
    return {}
  }
}

export function saveTuneSettings(patch: Partial<TuneSettings>) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...loadTuneSettings(), ...patch }))
  } catch {
    // Storage unavailable: the values just aren't remembered.
  }
}
