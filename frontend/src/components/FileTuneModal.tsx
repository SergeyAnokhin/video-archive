import { ChevronDown, ChevronUp, Play, Save, SlidersHorizontal, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { useConversionProfiles } from '../context/ConversionProfilesContext'
import { api, ApiError, tryApi } from '../api/client'
import { useBackendStatus } from '../hooks/useBackendStatus'
import type { FileEntry, FileMediaInfo, JobItem, TunePreviewClip, VariantOverride } from '../types/api'
import { presetRange } from '../utils/presetRange'
import { estimateFullSize, fragmentSeconds } from '../utils/sizeEstimate'
import { clipEncodeSeconds, clipWorkerName } from '../utils/tunePreviewTiming'
import { loadTuneSettings, saveTuneSettings } from '../utils/tuneSettings'
import { TunePreviewCompare, type TuneTileData } from './TunePreviewCompare'
import { ExecutionTargetSelect } from './ExecutionTargetSelect'
import { useExecutionTarget } from '../hooks/useExecutionTarget'
import './ConvertDialog.css'

interface FileTuneModalProps {
  file: FileEntry
  onClose: () => void
  onStarted: () => void
}

interface VariantRow {
  key: string
  maxDimension: string
  crf: string
  codec: string
  preset: string
  hardware: string
}

let rowCounter = 0
function newRow(patch: Partial<VariantRow> = {}): VariantRow {
  rowCounter += 1
  return { key: `row-${rowCounter}`, maxDimension: '', crf: '', codec: '', preset: '', hardware: '', ...patch }
}

function rowToOverride(row: VariantRow): VariantOverride {
  const override: VariantOverride = {}
  if (row.maxDimension) override.max_dimension = Number(row.maxDimension)
  if (row.crf) override.crf = Number(row.crf)
  if (row.codec) override.video_codec = row.codec
  if (row.preset) override.preset = row.preset
  if (row.hardware) override.hardware_accel = row.hardware
  return override
}

type TuneMode = 'preview' | 'full'

const MAX_PREVIEW_VARIANTS = 8
// Containers a browser plays natively. Any other original (wmv, avi, mkv...)
// gets a near-lossless H.264 reference clip as its "Original" tile instead of
// a raw stream the <video> element would reject.
const BROWSER_PLAYABLE_EXTENSIONS = ['mp4', 'm4v', 'webm']
const DEFAULT_CLIP_START = 10
const DEFAULT_CLIP_LENGTH = 10
const TERMINAL_ITEM_STATUSES = ['completed', 'failed', 'cancelled', 'skipped']
// The backend forgets a tuning session that nobody pinged for 10 minutes.
const HEARTBEAT_MS = 60_000
const POLL_MS = 1_500

function sessionUrl(sessionId: string): string {
  return `/api/tune-previews/sessions/${sessionId}`
}

const CODEC_OPTIONS = ['h265', 'h264', 'vp9', 'av1']

// Encoder engines the sweep can compare; hardware ones only when the backend's
// startup probe found them usable (`appInfo.hardware_accel`).
const HARDWARE_LABEL_KEY: Record<string, string> = {
  off: 'conversionProfiles.hardwareAccelOff',
  qsv: 'conversionProfiles.hardwareAccelQsv',
  vaapi: 'conversionProfiles.hardwareAccelVaapi',
}

// Common longest-side values in the range typically used for compact
// archival/test variants (480-1024px) so the dimension sweep can offer a
// standard-resolution checklist instead of typing a min/max/step range.
// `0` = no limit: the variant keeps the source resolution, whatever the
// profile's own max dimension says (the backend treats 0 as "not set").
const DIMENSION_PRESETS = [0, 480, 640, 720, 960, 1024]

const PRESET_OPTIONS = [
  'ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium', 'slow', 'slower', 'veryslow',
] as const

// Reuses the profile form's own preset labels (ConversionProfilesSection)
// instead of duplicating translated strings for the same 9 ffmpeg levels.
const PRESET_LABEL_KEY: Record<string, string> = {
  ultrafast: 'conversionProfiles.presetUltrafast',
  superfast: 'conversionProfiles.presetSuperfast',
  veryfast: 'conversionProfiles.presetVeryfast',
  faster: 'conversionProfiles.presetFaster',
  fast: 'conversionProfiles.presetFast',
  medium: 'conversionProfiles.presetMedium',
  slow: 'conversionProfiles.presetSlow',
  slower: 'conversionProfiles.presetSlower',
  veryslow: 'conversionProfiles.presetVeryslow',
}

const SWEEP_PARAMETERS = ['dimension', 'crf', 'codec', 'preset', 'hardware'] as const
type SweepParameter = (typeof SWEEP_PARAMETERS)[number]

// Centered on the app's own defaults (h265 CRF 26, Specification §7): a
// band around "good enough to archive" so the sweep still finishes
// quickly and every generated variant is a plausible real choice, not a
// throwaway extreme.
const DEFAULT_SWEEP_RANGES: Record<'crf', { min: number; max: number; step: number }> = {
  crf: { min: 18, max: 34, step: 4 },
}

function generateRange(min: number, max: number, step: number): number[] {
  const values: number[] = []
  for (let value = min; value <= max; value += step) {
    values.push(value)
  }
  return values
}

export function FileTuneModal({ file, onClose, onStarted }: FileTuneModalProps) {
  const { t } = useTranslation()
  const { profiles, loading, refresh: refreshProfiles, ensureDefaultProfile } = useConversionProfiles()
  const backendStatus = useBackendStatus()
  const hardwareInfo = backendStatus.phase === 'ready' ? backendStatus.appInfo.hardware_accel : null
  // QSV is always offered: this server may lack it while a remote worker has
  // it, and an engine missing on the machine that encodes falls back to CPU
  // (with a warning in the job log).
  const hardwareOptions = ['off', 'qsv', ...(hardwareInfo?.vaapi ? ['vaapi'] : [])]
  const [profileId, setProfileId] = useState(profiles.find((p) => p.is_default)?.id ?? profiles[0]?.id ?? '')
  const [rows, setRows] = useState<VariantRow[]>([])
  // Last-used inputs (utils/tuneSettings.ts) are the defaults; each field is
  // saved as the user edits it, so the next window opens with the same values.
  const [saved] = useState(loadTuneSettings)
  const [sweepParameter, setSweepParameter] = useState<SweepParameter>(
    SWEEP_PARAMETERS.find((option) => option === saved.sweepParameter) ?? 'crf',
  )
  const [sweepMin, setSweepMin] = useState(saved.sweepMin ?? String(DEFAULT_SWEEP_RANGES.crf.min))
  const [sweepMax, setSweepMax] = useState(saved.sweepMax ?? String(DEFAULT_SWEEP_RANGES.crf.max))
  const [sweepStep, setSweepStep] = useState(saved.sweepStep ?? String(DEFAULT_SWEEP_RANGES.crf.step))
  const [sweepCodecs, setSweepCodecs] = useState<string[]>(
    saved.sweepCodecs?.filter((codec) => CODEC_OPTIONS.includes(codec)) ?? [],
  )
  const [sweepDimensions, setSweepDimensions] = useState<number[]>(
    saved.sweepDimensions?.filter((value) => DIMENSION_PRESETS.includes(value)) ?? DIMENSION_PRESETS,
  )
  const [sweepHardware, setSweepHardware] = useState<string[]>(['off', 'qsv'])
  const [sweepPresetA, setSweepPresetA] = useState<string>(
    PRESET_OPTIONS.find((option) => option === saved.sweepPresetA) ?? 'fast',
  )
  const [sweepPresetB, setSweepPresetB] = useState<string>(
    PRESET_OPTIONS.find((option) => option === saved.sweepPresetB) ?? 'slow',
  )
  const [generateError, setGenerateError] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [sweepJobId, setSweepJobId] = useState<string | null>(null)
  const [submittedOverrides, setSubmittedOverrides] = useState<VariantOverride[]>([])
  const [items, setItems] = useState<JobItem[]>([])
  const pollRef = useRef<number | null>(null)

  // Preview-fragments mode (the default): short encoded clips compared in
  // synced players instead of full variant files written to the library.
  const hasDuration = (file.duration_seconds ?? 0) > 0
  const [mode, setMode] = useState<TuneMode>('preview')
  // A remembered fragment is kept as typed unless it doesn't fit this file
  // (starts past its end, or is longer than it): then the file-fitting
  // built-in default is used for this window only (the saved value stays).
  const [clipStart, setClipStart] = useState(() => {
    const fallback = String(hasDuration && (file.duration_seconds as number) < DEFAULT_CLIP_START + DEFAULT_CLIP_LENGTH ? 0 : DEFAULT_CLIP_START)
    const remembered = Number(saved.clipStart)
    const fits = saved.clipStart && Number.isFinite(remembered) && remembered >= 0 && (!hasDuration || remembered < (file.duration_seconds as number))
    return fits ? (saved.clipStart as string) : fallback
  })
  const { target: executionTarget, setTarget: setExecutionTarget, hasWorkers, effective: effectiveTarget } =
    useExecutionTarget()
  const [clipLength, setClipLength] = useState(() => {
    const fallback = String(hasDuration ? Math.min(DEFAULT_CLIP_LENGTH, Math.floor(file.duration_seconds as number)) || 1 : DEFAULT_CLIP_LENGTH)
    const remembered = Number(saved.clipLength)
    if (!saved.clipLength || !Number.isFinite(remembered) || remembered < 1) {
      return fallback
    }
    return String(hasDuration ? Math.min(remembered, Math.floor(file.duration_seconds as number)) || 1 : remembered)
  })
  const [previewJobId, setPreviewJobId] = useState<string | null>(null)
  const [previewOverrides, setPreviewOverrides] = useState<VariantOverride[]>([])
  // The running preview has an extra leading item: the encoded "Original" fragment.
  const [previewReference, setPreviewReference] = useState(false)
  const [previewRange, setPreviewRange] = useState({ start: 0, length: DEFAULT_CLIP_LENGTH })
  const [previewItems, setPreviewItems] = useState<JobItem[]>([])
  const [clips, setClips] = useState<TunePreviewClip[]>([])
  const [previewActive, setPreviewActive] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(true)
  const [maximized, setMaximized] = useState(false)
  const [sourceDuration, setSourceDuration] = useState<number | null>(file.duration_seconds ?? null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const sessionRef = useRef<string | null>(null)

  useEffect(() => {
    if (profileId || loading) {
      return
    }
    if (profiles.length > 0) {
      setProfileId(profiles.find((p) => p.is_default)?.id ?? profiles[0].id)
      return
    }
    void ensureDefaultProfile(t('conversionProfiles.default')).then((profile) => setProfileId(profile.id))
  }, [profiles, loading, profileId, ensureDefaultProfile, t])

  useEffect(() => {
    if (!sweepJobId) {
      return
    }
    async function poll() {
      const data = await tryApi<{ items: JobItem[] }>(`/api/jobs/${sweepJobId}/items`)
      if (data) {
        setItems(data.items)
      }
    }
    void poll()
    pollRef.current = window.setInterval(() => void poll(), 1500)
    return () => {
      if (pollRef.current) {
        window.clearInterval(pollRef.current)
      }
    }
  }, [sweepJobId])

  // Closing the window (or the tab) deletes the clips. `keepalive` lets the
  // request outlive the page; whatever still slips through is reported as
  // leftovers by the backend.
  const closeSession = useCallback(() => {
    const sessionId = sessionRef.current
    if (!sessionId) return
    sessionRef.current = null
    void fetch(sessionUrl(sessionId), { method: 'DELETE', keepalive: true })
      .catch(() => undefined)
      .finally(() => window.dispatchEvent(new Event('tune-previews-changed')))
  }, [])

  useEffect(() => {
    window.addEventListener('pagehide', closeSession)
    return () => {
      window.removeEventListener('pagehide', closeSession)
      closeSession()
    }
  }, [closeSession])

  useEffect(() => {
    if (!previewJobId) {
      return
    }
    let cancelled = false
    async function poll() {
      const sessionId = sessionRef.current
      const [data, session] = await Promise.all([
        tryApi<{ items: JobItem[] }>(`/api/jobs/${previewJobId}/items`),
        sessionId ? tryApi<{ clips: TunePreviewClip[] }>(sessionUrl(sessionId)) : Promise.resolve(null),
      ])
      if (cancelled) {
        return
      }
      if (session) {
        setClips(session.clips)
      }
      if (data) {
        setPreviewItems(data.items)
        const allDone =
          data.items.length === previewOverrides.length + (previewReference ? 1 : 0) &&
          data.items.every((item) => TERMINAL_ITEM_STATUSES.includes(item.status))
        setPreviewActive(!allDone)
      }
    }
    void poll()
    const timer = window.setInterval(() => void poll(), previewActive ? POLL_MS : HEARTBEAT_MS)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [previewJobId, previewActive, previewOverrides.length, previewReference])

  useEffect(() => {
    function onFullscreenChange() {
      if (!document.fullscreenElement) {
        setMaximized(false)
      }
    }
    document.addEventListener('fullscreenchange', onFullscreenChange)
    return () => document.removeEventListener('fullscreenchange', onFullscreenChange)
  }, [])

  function toggleMaximized() {
    if (maximized) {
      setMaximized(false)
      if (document.fullscreenElement) {
        void document.exitFullscreen().catch(() => undefined)
      }
      return
    }
    setMaximized(true)
    void dialogRef.current?.requestFullscreen?.().catch(() => undefined)
  }

  async function createSession(): Promise<string> {
    const created = await api<{ session_id: string }>('/api/tune-previews/sessions', {
      method: 'POST',
      body: { file_id: file.id },
    })
    sessionRef.current = created.session_id
    return created.session_id
  }

  async function handleStartPreview() {
    const start = Number(clipStart)
    const length = Number(clipLength)
    if (!Number.isFinite(start) || start < 0 || !Number.isFinite(length) || length < 1 || length > 60) {
      setError(t('tunePreview.invalidRange'))
      return
    }
    if (rows.length > MAX_PREVIEW_VARIANTS) {
      setError(t('tunePreview.tooMany', { max: MAX_PREVIEW_VARIANTS }))
      return
    }
    setStarting(true)
    setError(null)
    try {
      // A new run replaces the previous clips: closing the old session
      // cancels its job and deletes its files first.
      const previous = sessionRef.current
      if (previous) {
        sessionRef.current = null
        await tryApi(sessionUrl(previous), { method: 'DELETE' })
        window.dispatchEvent(new Event('tune-previews-changed'))
      }
      const overrides = rows.map(rowToOverride)
      const reference = !BROWSER_PLAYABLE_EXTENSIONS.includes(file.extension.toLowerCase().replace(/^\./, ''))
      const body = (sessionId: string) => ({
        session_id: sessionId,
        file_id: file.id,
        profile_id: profileId,
        variants: overrides,
        start_seconds: start,
        duration_seconds: length,
        reference_clip: reference,
        execution: effectiveTarget,
      })
      const job = await api<{ id: string }>('/api/jobs/tune-preview', {
        method: 'POST',
        body: body(await createSession()),
      })
      onStarted()
      setPreviewOverrides(overrides)
      setPreviewReference(reference)
      setPreviewRange({ start, length })
      setPreviewItems([])
      setClips([])
      setPreviewActive(true)
      setPreviewJobId(job.id)
      setSettingsOpen(false)
      if (!sourceDuration) {
        void tryApi<FileMediaInfo>(`/api/files/${file.id}/media-info`).then((info) =>
          setSourceDuration(info?.duration ?? null),
        )
      }
    } catch (err) {
      setError(err instanceof ApiError || err instanceof Error ? err.message : String(err))
    } finally {
      setStarting(false)
    }
  }

  function describeOverride(override: VariantOverride): string {
    const parts: string[] = []
    if (override.max_dimension === 0) parts.push(t('convertDialog.variantNoResize'))
    else if (override.max_dimension) parts.push(`${override.max_dimension}px`)
    if (override.crf !== undefined) parts.push(`CRF ${override.crf}`)
    if (override.video_codec) parts.push(override.video_codec.toUpperCase())
    if (override.preset) parts.push(t(PRESET_LABEL_KEY[override.preset]))
    if (override.hardware_accel) parts.push(t(HARDWARE_LABEL_KEY[override.hardware_accel] ?? override.hardware_accel))
    return parts.join(' · ')
  }

  function buildTiles(): TuneTileData[] {
    const clipOf = (item: JobItem | undefined) =>
      item?.output_ref ? clips.find((candidate) => candidate.relative_path === item.output_ref) : undefined
    const stateOf = (item: JobItem | undefined, clip: TunePreviewClip | undefined): TuneTileData['state'] => {
      if (item?.status === 'running') return 'encoding'
      if (item?.status === 'completed') return clip ? 'ready' : 'encoding'
      if (item && TERMINAL_ITEM_STATUSES.includes(item.status)) return 'failed'
      return 'pending'
    }

    let original: TuneTileData
    if (previewReference) {
      // The browser cannot play this file: its tile is the encoded fragment (item 0).
      const item = previewItems[0]
      const clip = clipOf(item)
      const state = stateOf(item, clip)
      original = {
        key: 'original',
        title: t('tunePreview.originalFragment'),
        src: state === 'ready' && clip ? `/api/files/${clip.file_id}/stream` : null,
        offset: 0,
        state,
        progress: item?.progress_pct ?? null,
        message: item?.message ?? null,
        sizeBytes: file.size_bytes,
        sizeIsEstimate: false,
        sizeRatio: null,
        encodeSeconds: clipEncodeSeconds(item),
        workerName: clipWorkerName(item),
        isOriginal: true,
      }
    } else {
      original = {
        key: 'original',
        title: t('tunePreview.original'),
        src: `/api/files/${file.id}/stream`,
        offset: previewRange.start,
        state: 'ready',
        progress: null,
        message: null,
        sizeBytes: file.size_bytes,
        sizeIsEstimate: false,
        sizeRatio: null,
        encodeSeconds: null,
        workerName: null,
        isOriginal: true,
      }
    }
    const variantTiles = previewOverrides.map((override, index): TuneTileData => {
      const item = previewItems[index + (previewReference ? 1 : 0)]
      const clip = clipOf(item)
      const state = stateOf(item, clip)
      // Whole-file size at these parameters, extrapolated from the fragment.
      const estimate = estimateFullSize(
        clip?.size_bytes ?? null,
        fragmentSeconds(previewRange.start, previewRange.length, sourceDuration),
        sourceDuration,
      )
      return {
        key: `variant-${index}`,
        title: describeOverride(override) || t('tunePreview.baseProfile'),
        src: state === 'ready' && clip ? `/api/files/${clip.file_id}/stream` : null,
        offset: 0,
        state,
        progress: item?.progress_pct ?? null,
        message: item?.message ?? null,
        sizeBytes: estimate ?? clip?.size_bytes ?? null,
        sizeIsEstimate: estimate !== null,
        sizeRatio: estimate !== null && file.size_bytes > 0 ? estimate / file.size_bytes : null,
        encodeSeconds: state === 'ready' ? clipEncodeSeconds(item) : null,
        workerName: clipWorkerName(item),
        isOriginal: false,
      }
    })
    return [original, ...variantTiles]
  }

  async function handleStart() {
    setStarting(true)
    setError(null)
    try {
      const overrides = rows.map(rowToOverride)
      const job = await api<{ id: string }>('/api/jobs/convert-file', {
        method: 'POST',
        body: {
          file_id: file.id,
          profile_id: profileId,
          mode: 'test',
          variants: overrides,
        },
      })
      onStarted()
      setSubmittedOverrides(overrides)
      setSweepJobId(job.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setStarting(false)
    }
  }

  function removeRow(key: string) {
    setRows((current) => current.filter((row) => row.key !== key))
  }

  function toggleSweepCodec(codec: string) {
    const next = sweepCodecs.includes(codec) ? sweepCodecs.filter((c) => c !== codec) : [...sweepCodecs, codec]
    setSweepCodecs(next)
    saveTuneSettings({ sweepCodecs: next })
  }

  function toggleSweepDimension(value: number) {
    const next = sweepDimensions.includes(value) ? sweepDimensions.filter((v) => v !== value) : [...sweepDimensions, value]
    setSweepDimensions(next)
    saveTuneSettings({ sweepDimensions: next })
  }

  // One variant per preset from A to B inclusive. Rebuilt whenever A or B changes, so the list
  // below the selectors never keeps variants of a previous pick.
  function applyPresetRange(a: string, b: string) {
    if (a === b) {
      setRows([])
      setGenerateError(t('convertDialog.variantsGenerateErrorPreset'))
      return
    }
    setGenerateError(null)
    setRows(presetRange(PRESET_OPTIONS, a as (typeof PRESET_OPTIONS)[number], b as (typeof PRESET_OPTIONS)[number]).map((preset) => newRow({ preset })))
  }

  function handleGenerate() {
    setGenerateError(null)

    if (sweepParameter === 'codec') {
      if (sweepCodecs.length === 0) {
        setGenerateError(t('convertDialog.variantsGenerateErrorCodec'))
        return
      }
      setRows(sweepCodecs.map((codec) => newRow({ codec })))
      return
    }

    if (sweepParameter === 'dimension') {
      if (sweepDimensions.length === 0) {
        setGenerateError(t('convertDialog.variantsGenerateErrorDimension'))
        return
      }
      setRows(sweepDimensions.map((value) => newRow({ maxDimension: String(value) })))
      return
    }

    if (sweepParameter === 'hardware') {
      const chosen = hardwareOptions.filter((option) => sweepHardware.includes(option))
      if (chosen.length === 0) {
        setGenerateError(t('convertDialog.variantsGenerateErrorHardware'))
        return
      }
      setRows(chosen.map((hardware) => newRow({ hardware })))
      return
    }

    if (sweepParameter === 'preset') {
      applyPresetRange(sweepPresetA, sweepPresetB)
      return
    }

    const min = Number(sweepMin)
    const max = Number(sweepMax)
    const step = Number(sweepStep)
    if (!sweepMin || !sweepMax || !sweepStep || Number.isNaN(min) || Number.isNaN(max) || Number.isNaN(step) || min > max || step <= 0) {
      setGenerateError(t('convertDialog.variantsGenerateError'))
      return
    }

    const values = generateRange(min, max, step)
    setRows(values.map((value) => newRow({ crf: String(value) })))
  }

  const baseProfile = profiles.find((p) => p.id === profileId)
  const previewing = mode === 'preview' && previewJobId !== null
  // Esc follows the backdrop rule below: with encoded clips on screen only the buttons close.
  // In the focused full-screen comparison it just goes back to the normal window.
  useEscapeClose(() => {
    if (maximized) {
      toggleMaximized()
    } else if (!previewing) {
      onClose()
    }
  })
  // The maximized comparison shows nothing but the player toolbar and the clips.
  const showSettings = !sweepJobId && !maximized && (mode === 'full' || settingsOpen)

  return (
    // A stray drag that ends on the backdrop must not close a window with
    // freshly encoded clips in it, so once previews exist only the buttons close it.
    <div
      className={`convert-dialog-overlay${maximized ? ' convert-dialog-overlay--maximized' : ''}`}
      onClick={previewing ? undefined : onClose}
    >
      <div
        ref={dialogRef}
        className={`convert-dialog${previewing ? ' convert-dialog--tune-compare' : ''}${maximized ? ' convert-dialog--maximized' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={t('convertDialog.tuneFileTitle')}
        onClick={(event) => event.stopPropagation()}
      >
        {!maximized && (
          <>
            <h2 className="convert-dialog__title">
              <SlidersHorizontal size={18} /> {t('convertDialog.tuneFileTitle')}
            </h2>
            <p className="convert-dialog__hint">{file.file_name}</p>
          </>
        )}

        <div className="convert-dialog__panel">
          {!sweepJobId && !previewJobId && (
            <div className="tune-mode" role="group" aria-label={t('tunePreview.mode')}>
              {(['preview', 'full'] as const).map((id) => (
                <button
                  key={id}
                  type="button"
                  className={`convert-dialog__button${mode === id ? ' convert-dialog__button--primary' : ''}`}
                  aria-pressed={mode === id}
                  onClick={() => setMode(id)}
                >
                  {t(`tunePreview.mode_${id}`)}
                </button>
              ))}
            </div>
          )}

          {mode === 'preview' && previewJobId && !maximized && (
            <div className="convert-dialog__actions tune-compare__settings-toggle">
              <button
                type="button"
                className="convert-dialog__button"
                onClick={() => setSettingsOpen((open) => !open)}
                aria-expanded={settingsOpen}
              >
                {settingsOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />} {t('tunePreview.parameters')}
              </button>
            </div>
          )}

          {!maximized && (mode === 'full' || settingsOpen) && (
          <label className="convert-dialog__label">
            {t('convertDialog.profile')}
            <select
              className="convert-dialog__input"
              value={profileId}
              onChange={(event) => setProfileId(event.target.value)}
            >
              {profiles.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.name}
                </option>
              ))}
            </select>
          </label>
          )}

          {showSettings && (
            <>
              <p className="convert-dialog__hint">
                {mode === 'preview' ? t('tunePreview.hint') : t('convertDialog.variantsHint')}
              </p>

              <label className="convert-dialog__label">
                {t('convertDialog.variantsParameter')}
                <select
                  className="convert-dialog__input"
                  value={sweepParameter}
                  onChange={(event) => {
                    const next = event.target.value as SweepParameter
                    setSweepParameter(next)
                    saveTuneSettings({ sweepParameter: next })
                  }}
                >
                  <option value="dimension">{t('convertDialog.variantsParameterDimension')}</option>
                  <option value="crf">{t('convertDialog.variantsParameterCrf')}</option>
                  <option value="codec">{t('convertDialog.variantsParameterCodec')}</option>
                  <option value="preset">{t('convertDialog.variantsParameterPreset')}</option>
                  <option value="hardware">{t('convertDialog.variantsParameterHardware')}</option>
                </select>
              </label>

              {sweepParameter === 'hardware' ? (
                <>
                  <div className="convert-dialog__codec-options">
                    {hardwareOptions.map((option) => (
                      <label key={option} className="convert-dialog__checkbox">
                        <input
                          type="checkbox"
                          checked={sweepHardware.includes(option)}
                          onChange={() =>
                            setSweepHardware((current) =>
                              current.includes(option) ? current.filter((value) => value !== option) : [...current, option],
                            )
                          }
                        />
                        {t(HARDWARE_LABEL_KEY[option])}
                        {option === 'qsv' && hardwareInfo && !hardwareInfo.qsv
                          ? ` (${t('conversionProfiles.hardwareAccelUnavailable')})`
                          : ''}
                      </label>
                    ))}
                  </div>
                  <p className="convert-dialog__hint">{t('convertDialog.variantsHardwareHint')}</p>
                </>
              ) : sweepParameter === 'preset' ? (
                <div className="convert-dialog__sweep-range">
                  <label className="convert-dialog__label">
                    {t('convertDialog.variantsPresetA')}
                    <select
                      className="convert-dialog__input"
                      value={sweepPresetA}
                      onChange={(event) => {
                        setSweepPresetA(event.target.value)
                        saveTuneSettings({ sweepPresetA: event.target.value })
                        applyPresetRange(event.target.value, sweepPresetB)
                      }}
                    >
                      {PRESET_OPTIONS.map((preset) => (
                        <option key={preset} value={preset}>
                          {t(PRESET_LABEL_KEY[preset])}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="convert-dialog__label">
                    {t('convertDialog.variantsPresetB')}
                    <select
                      className="convert-dialog__input"
                      value={sweepPresetB}
                      onChange={(event) => {
                        setSweepPresetB(event.target.value)
                        saveTuneSettings({ sweepPresetB: event.target.value })
                        applyPresetRange(sweepPresetA, event.target.value)
                      }}
                    >
                      {PRESET_OPTIONS.map((preset) => (
                        <option key={preset} value={preset}>
                          {t(PRESET_LABEL_KEY[preset])}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              ) : sweepParameter === 'codec' ? (
                <div className="convert-dialog__codec-options">
                  {CODEC_OPTIONS.map((codec) => (
                    <label key={codec} className="convert-dialog__checkbox">
                      <input
                        type="checkbox"
                        checked={sweepCodecs.includes(codec)}
                        onChange={() => toggleSweepCodec(codec)}
                      />
                      {codec.toUpperCase()}
                    </label>
                  ))}
                </div>
              ) : sweepParameter === 'dimension' ? (
                <div className="convert-dialog__codec-options">
                  {DIMENSION_PRESETS.map((value) => (
                    <label key={value} className="convert-dialog__checkbox">
                      <input
                        type="checkbox"
                        checked={sweepDimensions.includes(value)}
                        onChange={() => toggleSweepDimension(value)}
                      />
                      {value === 0 ? t('convertDialog.variantNoResize') : `${value}px`}
                    </label>
                  ))}
                </div>
              ) : (
                <div className="convert-dialog__sweep-range">
                  <input
                    type="number"
                    placeholder={t('convertDialog.variantsMin')}
                    value={sweepMin}
                    onChange={(event) => {
                      setSweepMin(event.target.value)
                      saveTuneSettings({ sweepMin: event.target.value })
                    }}
                  />
                  <input
                    type="number"
                    placeholder={t('convertDialog.variantsMax')}
                    value={sweepMax}
                    onChange={(event) => {
                      setSweepMax(event.target.value)
                      saveTuneSettings({ sweepMax: event.target.value })
                    }}
                  />
                  <input
                    type="number"
                    placeholder={t('convertDialog.variantsStep')}
                    value={sweepStep}
                    onChange={(event) => {
                      setSweepStep(event.target.value)
                      saveTuneSettings({ sweepStep: event.target.value })
                    }}
                  />
                </div>
              )}

              {generateError && (
                <p className="convert-dialog__hint convert-dialog__hint--error">{generateError}</p>
              )}

              <div className="convert-dialog__actions">
                <button type="button" className="convert-dialog__button" onClick={handleGenerate}>
                  <SlidersHorizontal size={14} /> {t('convertDialog.variantsGenerate')}
                </button>
              </div>

              {rows.length > 0 && (
                <>
                  <p className="convert-dialog__hint">{t('convertDialog.variantsGenerated')}</p>
                  {rows.map((row) => (
                    <div key={row.key} className="convert-dialog__variant-row">
                      <span>
                        {row.maxDimension &&
                          `${t('convertDialog.variantMaxDimension')}: ${row.maxDimension === '0' ? t('convertDialog.variantNoResize') : row.maxDimension}`}
                        {row.crf && `${t('convertDialog.variantCrf')}: ${row.crf}`}
                        {row.codec && row.codec.toUpperCase()}
                        {row.preset && `${t('convertDialog.variantPreset')}: ${t(PRESET_LABEL_KEY[row.preset])}`}
                        {row.hardware && t(HARDWARE_LABEL_KEY[row.hardware] ?? row.hardware)}
                      </span>
                      <button
                        type="button"
                        className="convert-dialog__button convert-dialog__button--icon"
                        onClick={() => removeRow(row.key)}
                        aria-label={t('convertDialog.variantsRemove')}
                        title={t('convertDialog.variantsRemove')}
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </>
              )}

              {mode === 'preview' && (
                <div className="convert-dialog__sweep-range">
                  <label className="convert-dialog__label">
                    {t('tunePreview.start')}
                    <input
                      type="number"
                      min={0}
                      value={clipStart}
                      onChange={(event) => {
                        setClipStart(event.target.value)
                        saveTuneSettings({ clipStart: event.target.value })
                      }}
                    />
                  </label>
                  <label className="convert-dialog__label">
                    {t('tunePreview.length')}
                    <input
                      type="number"
                      min={1}
                      max={60}
                      value={clipLength}
                      onChange={(event) => {
                        setClipLength(event.target.value)
                        saveTuneSettings({ clipLength: event.target.value })
                      }}
                    />
                  </label>
                </div>
              )}

              {mode === 'preview' && hasWorkers && (
                <ExecutionTargetSelect value={executionTarget} onChange={setExecutionTarget} />
              )}

              {mode === 'preview' && rows.length > MAX_PREVIEW_VARIANTS && (
                <p className="convert-dialog__hint convert-dialog__hint--warning">
                  {t('tunePreview.tooMany', { max: MAX_PREVIEW_VARIANTS })}
                </p>
              )}

              {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

              <div className="convert-dialog__actions">
                <button
                  type="button"
                  className="convert-dialog__button convert-dialog__button--primary"
                  onClick={mode === 'preview' ? handleStartPreview : handleStart}
                  disabled={
                    starting ||
                    !profileId ||
                    rows.length === 0 ||
                    (mode === 'preview' && rows.length > MAX_PREVIEW_VARIANTS)
                  }
                >
                  <Play size={14} /> {mode === 'preview' ? t('tunePreview.generate') : t('convertDialog.start')}
                </button>
                <button type="button" className="convert-dialog__button" onClick={onClose}>
                  <X size={14} /> {t('convertDialog.cancel')}
                </button>
              </div>
            </>
          )}

          {previewing && (
            <>
              <TunePreviewCompare
                tiles={buildTiles()}
                duration={previewRange.length}
                maximized={maximized}
                onToggleMaximize={toggleMaximized}
              />
              {!maximized && previewActive && <p className="convert-dialog__hint">{t('tunePreview.encodingHint')}</p>}
              {!maximized && (
                <div className="convert-dialog__actions">
                  <button type="button" className="convert-dialog__button" onClick={onClose}>
                    <X size={14} /> {t('tunePreview.closeAndDelete')}
                  </button>
                </div>
              )}
            </>
          )}

          {sweepJobId && baseProfile && (
            <div className="convert-dialog__results">
              <p className="convert-dialog__hint">{t('convertDialog.resultsHint')}</p>
              {items.length === 0 && <p className="convert-dialog__hint">{t('convertDialog.resultsWaiting')}</p>}
              {items.map((item, index) => (
                <VariantResultRow
                  key={item.id}
                  item={item}
                  override={submittedOverrides[index] ?? {}}
                  baseProfile={baseProfile}
                  onPromoted={refreshProfiles}
                />
              ))}
              <div className="convert-dialog__actions">
                <button type="button" className="convert-dialog__button" onClick={onClose}>
                  <X size={14} /> {t('convertDialog.close')}
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

interface VariantResultRowProps {
  item: JobItem
  override: VariantOverride
  baseProfile: {
    video_codec: string
    container: string
    max_dimension: number | null
    crf: number
    drop_audio: boolean
    preset: string
    hardware_accel: string
  }
  onPromoted: () => Promise<void>
}

function VariantResultRow({ item, override, baseProfile, onPromoted }: VariantResultRowProps) {
  const { t } = useTranslation()
  const [promoting, setPromoting] = useState(false)
  const [name, setName] = useState('')
  const [saving, setSaving] = useState(false)

  async function handleSave() {
    setSaving(true)
    try {
      await tryApi('/api/conversion-profiles', {
        method: 'POST',
        body: {
          name,
          video_codec: override.video_codec ?? baseProfile.video_codec,
          container: baseProfile.container,
          // 0 = "keep the source resolution" -> a profile with no limit (null).
          max_dimension: override.max_dimension === undefined ? baseProfile.max_dimension : override.max_dimension || null,
          crf: override.crf ?? baseProfile.crf,
          drop_audio: baseProfile.drop_audio,
          preset: override.preset ?? baseProfile.preset,
          hardware_accel: override.hardware_accel ?? baseProfile.hardware_accel,
        },
      })
      await onPromoted()
      setPromoting(false)
      setName('')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="convert-dialog__result-row">
      <span>{item.item_key ?? item.id}</span>
      <span className={`convert-dialog__result-status convert-dialog__result-status--${item.status}`}>
        {t(`jobs.itemStatus.${item.status}`, item.status)}
      </span>
      {item.status === 'completed' && !promoting && (
        <button type="button" className="convert-dialog__button" onClick={() => setPromoting(true)}>
          <Save size={14} /> {t('convertDialog.saveAsProfile')}
        </button>
      )}
      {promoting && (
        <>
          <input
            className="convert-dialog__input"
            placeholder={t('convertDialog.saveAsProfileNamePlaceholder')}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={handleSave}
            disabled={saving || !name}
          >
            <Save size={14} /> {t('conversionProfiles.save')}
          </button>
        </>
      )}
    </div>
  )
}
