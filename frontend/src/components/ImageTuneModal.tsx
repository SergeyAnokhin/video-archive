import { Check, Plus, Save, SlidersHorizontal, Trash2, Wand2, X } from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api } from '../api/client'
import { useImageProfiles } from '../hooks/useImageProfiles'
import type { FileEntry, ImageProfile, ImageTuneApplyResponse, ImageTuneRunResponse, ImageTuneVariant } from '../types/api'
import { formatSize } from '../utils/format'
import {
  DEFAULT_VIEWPORT,
  clampViewport,
  computeVideoRect,
  panBy,
  zoomAt,
  type Size,
  type TuneViewport,
} from '../utils/tuneViewport'
import './ConvertDialog.css'
import './TunePreviewCompare.css'
import './ImageTuneModal.css'

interface ImageTuneModalProps {
  file: FileEntry
  onClose: () => void
  /** The library file was replaced: reload the listing. */
  onApplied: () => void
}

interface VariantRow {
  key: string
  maxDimension: string // '' = keep the size
  quality: string
}

// Standard long-side caps offered in the dimension field (any value may be typed).
const DIMENSION_PRESETS = [3840, 2560, 1920, 1600, 1280, 1024, 800]
const QUALITY_SWEEP = [95, 85, 75, 65, 55]

let rowCounter = 0
function newRow(maxDimension = '', quality = '85'): VariantRow {
  rowCounter += 1
  return { key: `row-${rowCounter}`, maxDimension, quality }
}

function clampQuality(raw: string): number {
  const value = Math.round(Number(raw))
  return Number.isFinite(value) ? Math.min(100, Math.max(1, value)) : 85
}

interface TileData {
  key: string
  title: string
  src: string
  sizeBytes: number
  details: string
}

export function ImageTuneModal({ file, onClose, onApplied }: ImageTuneModalProps) {
  const { t } = useTranslation()
  const { profiles, refresh: refreshProfiles } = useImageProfiles()

  const [rows, setRows] = useState<VariantRow[]>(() => [newRow('1920', '85'), newRow('1920', '75'), newRow('1280', '75')])
  const [progressive, setProgressive] = useState(true)
  const [result, setResult] = useState<ImageTuneRunResponse | null>(null)
  // Same rule as the backdrop: once variants are rendered only the buttons close it.
  useEscapeClose(() => {
    if (!result) {
      onClose()
    }
  })
  const [nonce, setNonce] = useState(0)
  const [running, setRunning] = useState(false)
  const [selected, setSelected] = useState<number | null>(null)
  const [viewport, setViewport] = useState<TuneViewport>(DEFAULT_VIEWPORT)
  const [error, setError] = useState<string | null>(null)
  const [applying, setApplying] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [profileName, setProfileName] = useState('')
  // The file as it is now: replaced by Apply while this window stays open.
  const [current, setCurrent] = useState({ name: file.file_name, size: file.size_bytes })

  // The first default profile pre-fills the first row, so "tune against my profile" is one click.
  const prefilled = useRef(false)
  useEffect(() => {
    if (prefilled.current) return
    const profile = profiles.find((p) => p.is_default)
    if (!profile) return
    prefilled.current = true
    setRows((current) => [rowFromProfile(profile), ...current])
    setProgressive(profile.progressive)
  }, [profiles])

  // Closing the window (or the tab) drops the scratch variants on the backend.
  const sessionRef = useRef<string | null>(null)
  const closeSession = useCallback(() => {
    const sessionId = sessionRef.current
    if (!sessionId) return
    sessionRef.current = null
    void fetch(`/api/image-tune/${sessionId}`, { method: 'DELETE', keepalive: true }).catch(() => undefined)
  }, [])
  useEffect(() => {
    window.addEventListener('pagehide', closeSession)
    return () => {
      window.removeEventListener('pagehide', closeSession)
      closeSession()
    }
  }, [closeSession])

  function updateRow(key: string, patch: Partial<VariantRow>) {
    setRows((current) => current.map((row) => (row.key === key ? { ...row, ...patch } : row)))
  }

  function qualitySweep() {
    const base = rows[0]?.maxDimension ?? ''
    setRows(QUALITY_SWEEP.map((quality) => newRow(base, String(quality))))
  }

  function sizeSweep() {
    const quality = rows[0]?.quality ?? '85'
    setRows(['', ...DIMENSION_PRESETS.slice(0, 5).map(String)].map((dimension) => newRow(dimension, quality)))
  }

  async function handleRun() {
    setRunning(true)
    setError(null)
    setNotice(null)
    try {
      const response = await api<ImageTuneRunResponse>('/api/image-tune/run', {
        method: 'POST',
        body: {
          file_id: file.id,
          session_id: sessionRef.current,
          variants: rows.map((row) => ({
            max_dimension: row.maxDimension ? Number(row.maxDimension) : null,
            quality: clampQuality(row.quality),
            progressive,
          })),
        },
      })
      sessionRef.current = response.session_id
      setResult(response)
      setNonce((value) => value + 1)
      setSelected(null)
      setViewport(DEFAULT_VIEWPORT)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setRunning(false)
    }
  }

  const chosen: ImageTuneVariant | null = result && selected !== null ? (result.variants[selected] ?? null) : null

  async function handleApply() {
    if (!chosen) return
    if (!window.confirm(t('imageTune.applyConfirm', { name: current.name }))) return
    setApplying(true)
    setError(null)
    setNotice(null)
    try {
      const applied = await api<ImageTuneApplyResponse>('/api/image-tune/apply', {
        method: 'POST',
        body: { file_id: file.id, max_dimension: chosen.max_dimension, quality: chosen.quality, progressive: chosen.progressive },
      })
      setNotice(
        t('imageTune.applied', {
          name: applied.file_name,
          before: formatSize(applied.source_size_bytes),
          after: formatSize(applied.size_bytes),
          width: applied.width,
          height: applied.height,
        }),
      )
      setCurrent({ name: applied.file_name, size: applied.size_bytes })
      setResult(null)
      setSelected(null)
      onApplied()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setApplying(false)
    }
  }

  async function handleSaveProfile() {
    if (!chosen || !profileName.trim()) return
    setError(null)
    try {
      await api('/api/image-profiles', {
        method: 'POST',
        body: {
          name: profileName.trim(),
          max_dimension: chosen.max_dimension,
          quality: chosen.quality,
          progressive: chosen.progressive,
        },
      })
      setNotice(t('imageTune.profileSaved', { name: profileName.trim() }))
      setProfileName('')
      await refreshProfiles()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  const tiles: TileData[] = result
    ? [
        {
          key: 'original',
          title: t('imageTune.original'),
          src: `/api/files/${file.id}/stream?v=${nonce}`,
          sizeBytes: current.size,
          details: `${result.original.width}×${result.original.height} · ${formatSize(current.size)}`,
        },
        ...result.variants.map((variant) => ({
          key: `variant-${variant.index}`,
          title: t('imageTune.variantTitle', {
            dimension: variant.max_dimension ? `${variant.max_dimension}px` : t('imageTune.originalSize'),
            quality: variant.quality,
          }),
          src: `/api/image-tune/${result.session_id}/variants/${variant.index}?v=${nonce}`,
          sizeBytes: variant.size_bytes,
          details: `${variant.width}×${variant.height} · ${formatSize(variant.size_bytes)} (${formatDelta(variant.size_bytes, current.size)})`,
        })),
      ]
    : []

  return (
    <div className="convert-dialog-overlay" onClick={result ? undefined : onClose}>
      <div
        className="convert-dialog convert-dialog--tune-compare"
        role="dialog"
        aria-modal="true"
        aria-label={t('imageTune.title')}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">
          <SlidersHorizontal size={18} /> {t('imageTune.title')}
        </h2>
        <p className="convert-dialog__hint">
          {current.name} · {formatSize(current.size)}
        </p>

        <div className="convert-dialog__panel">
          <p className="convert-dialog__hint">{t('imageTune.hint')}</p>

          <datalist id="image-tune-dimensions">
            {DIMENSION_PRESETS.map((value) => (
              <option key={value} value={value} />
            ))}
          </datalist>

          {rows.map((row) => (
            <div key={row.key} className="image-tune__row">
              <label className="image-tune__field">
                {t('imageTune.dimension')}
                <input
                  className="convert-dialog__input"
                  type="number"
                  min={16}
                  list="image-tune-dimensions"
                  value={row.maxDimension}
                  placeholder={t('imageTune.dimensionPlaceholder')}
                  onChange={(event) => updateRow(row.key, { maxDimension: event.target.value })}
                />
              </label>
              <label className="image-tune__field">
                {t('imageTune.quality')}
                <input
                  className="convert-dialog__input"
                  type="number"
                  min={1}
                  max={100}
                  value={row.quality}
                  onChange={(event) => updateRow(row.key, { quality: event.target.value })}
                />
              </label>
              <button
                type="button"
                className="convert-dialog__button convert-dialog__button--icon"
                onClick={() => setRows((current) => current.filter((r) => r.key !== row.key))}
                disabled={rows.length <= 1}
                aria-label={t('imageTune.removeVariant')}
                title={t('imageTune.removeVariant')}
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}

          <div className="convert-dialog__actions">
            <button
              type="button"
              className="convert-dialog__button"
              onClick={() => setRows((current) => [...current, newRow(current[current.length - 1]?.maxDimension ?? '', current[current.length - 1]?.quality ?? '85')])}
              disabled={rows.length >= 8}
            >
              <Plus size={14} /> {t('imageTune.addVariant')}
            </button>
            <button type="button" className="convert-dialog__button" onClick={qualitySweep}>
              {t('imageTune.qualitySweep')}
            </button>
            <button type="button" className="convert-dialog__button" onClick={sizeSweep}>
              {t('imageTune.sizeSweep')}
            </button>
            {profiles.length > 0 && (
              <select
                className="convert-dialog__input image-tune__profile-select"
                value=""
                aria-label={t('imageTune.loadProfile')}
                onChange={(event) => {
                  const profile = profiles.find((p) => p.id === event.target.value)
                  if (profile) {
                    setRows((current) => (current.length >= 8 ? current : [...current, rowFromProfile(profile)]))
                    setProgressive(profile.progressive)
                  }
                }}
              >
                <option value="">{t('imageTune.loadProfile')}</option>
                {profiles.map((profile) => (
                  <option key={profile.id} value={profile.id}>
                    {profile.name}
                  </option>
                ))}
              </select>
            )}
            <label className="image-tune__check">
              <input type="checkbox" checked={progressive} onChange={(event) => setProgressive(event.target.checked)} />
              {t('imageTune.progressive')}
            </label>
          </div>

          <div className="convert-dialog__actions">
            <button type="button" className="convert-dialog__button convert-dialog__button--primary" onClick={() => void handleRun()} disabled={running || applying}>
              <Wand2 size={14} /> {running ? t('imageTune.running') : t('imageTune.run')}
            </button>
          </div>

          {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}
          {notice && <p className="convert-dialog__hint">{notice}</p>}

          {result && (
            <div className="tune-compare">
              <div className="tune-compare__toolbar">
                <span className="tune-compare__zoom">{Math.round(viewport.zoom * 100)}%</span>
                <button
                  type="button"
                  className="convert-dialog__button"
                  onClick={() => setViewport(DEFAULT_VIEWPORT)}
                  disabled={viewport.zoom === 1 && viewport.cx === 0.5 && viewport.cy === 0.5}
                >
                  {t('imageTune.zoomReset')}
                </button>
              </div>
              <div className="image-tune__grid">
                {tiles.map((tile, index) => (
                  <ImageTile
                    key={`${tile.key}-${nonce}`}
                    tile={tile}
                    viewport={viewport}
                    selected={index > 0 && selected === index - 1}
                    selectable={index > 0}
                    onSelect={() => setSelected((current) => (current === index - 1 ? null : index - 1))}
                    onViewport={setViewport}
                  />
                ))}
              </div>
              <p className="convert-dialog__hint">{chosen ? '' : t('imageTune.applyHint')}</p>
              {chosen && (
                <div className="convert-dialog__actions">
                  <button type="button" className="convert-dialog__button convert-dialog__button--primary" onClick={() => void handleApply()} disabled={applying}>
                    <Check size={14} /> {t('imageTune.apply')}
                  </button>
                  <input
                    className="convert-dialog__input image-tune__profile-name"
                    value={profileName}
                    placeholder={t('imageTune.profileName')}
                    onChange={(event) => setProfileName(event.target.value)}
                  />
                  <button type="button" className="convert-dialog__button" onClick={() => void handleSaveProfile()} disabled={!profileName.trim()}>
                    <Save size={14} /> {t('imageTune.saveAsProfile')}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="convert-dialog__actions">
          <button type="button" className="convert-dialog__button" onClick={onClose}>
            <X size={14} /> {t('settings.cancel')}
          </button>
        </div>
      </div>
    </div>
  )
}

function rowFromProfile(profile: ImageProfile): VariantRow {
  return newRow(profile.max_dimension ? String(profile.max_dimension) : '', String(profile.quality))
}

function formatDelta(size: number, original: number): string {
  if (original <= 0) return ''
  const percent = Math.round((1 - size / original) * 100)
  return `${percent >= 0 ? '−' : '+'}${Math.abs(percent)}%`
}

interface ImageTileProps {
  tile: TileData
  viewport: TuneViewport
  selected: boolean
  selectable: boolean
  onSelect: () => void
  onViewport: (update: (current: TuneViewport) => TuneViewport) => void
}

function ImageTile({ tile, viewport, selected, selectable, onSelect, onViewport }: ImageTileProps) {
  const { t } = useTranslation()
  const stageRef = useRef<HTMLDivElement>(null)
  const [stageSize, setStageSize] = useState<Size>({ w: 0, h: 0 })
  const [imageSize, setImageSize] = useState<Size>({ w: 0, h: 0 })
  const [failed, setFailed] = useState(false)
  const drag = useRef<{ x: number; y: number } | null>(null)

  useLayoutEffect(() => {
    const element = stageRef.current
    if (!element) return
    const update = () => setStageSize({ w: element.clientWidth, h: element.clientHeight })
    update()
    const observer = new ResizeObserver(update)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  // Latest geometry for the non-passive wheel listener (React's onWheel is passive).
  const latest = useRef({ stageSize, imageSize, zoom: viewport.zoom })
  useEffect(() => {
    latest.current = { stageSize, imageSize, zoom: viewport.zoom }
  })
  useEffect(() => {
    const element = stageRef.current
    if (!element) return
    const handler = (event: WheelEvent) => {
      const { stageSize: tileSize, imageSize: size, zoom } = latest.current
      if (!size.w) return
      event.preventDefault()
      const box = element.getBoundingClientRect()
      const anchor = { x: event.clientX - box.left, y: event.clientY - box.top }
      const next = zoom * Math.exp(-event.deltaY * 0.0015)
      onViewport((current) => zoomAt(current, next, anchor, tileSize, size, 'contain'))
    }
    element.addEventListener('wheel', handler, { passive: false })
    return () => element.removeEventListener('wheel', handler)
  }, [onViewport])

  const ready = imageSize.w > 0 && stageSize.w > 0
  const rect = ready ? computeVideoRect(viewport, stageSize, imageSize, 'contain') : null
  const zoom = ready ? clampViewport(viewport, stageSize, imageSize, 'contain').zoom : 1

  return (
    <div className={`tune-tile${selected ? ' tune-tile--selected' : ''}`}>
      <div
        ref={stageRef}
        className={`tune-tile__stage${zoom > 1 ? ' tune-tile__stage--pannable' : ''}`}
        onPointerDown={(event) => {
          if (!ready) return
          event.currentTarget.setPointerCapture(event.pointerId)
          drag.current = { x: event.clientX, y: event.clientY }
        }}
        onPointerMove={(event) => {
          if (!drag.current) return
          const dx = event.clientX - drag.current.x
          const dy = event.clientY - drag.current.y
          drag.current = { x: event.clientX, y: event.clientY }
          onViewport((current) => panBy(current, dx, dy, stageSize, imageSize, 'contain'))
        }}
        onPointerUp={() => {
          drag.current = null
        }}
        onPointerCancel={() => {
          drag.current = null
        }}
        onDoubleClick={() => onViewport(() => DEFAULT_VIEWPORT)}
      >
        <img
          className="tune-tile__video"
          style={rect ? { width: rect.width, height: rect.height, left: rect.left, top: rect.top } : { visibility: 'hidden' }}
          src={tile.src}
          alt={tile.title}
          draggable={false}
          onLoad={(event) => setImageSize({ w: event.currentTarget.naturalWidth, h: event.currentTarget.naturalHeight })}
          onError={() => setFailed(true)}
        />
        {failed && <div className="tune-tile__status tune-tile__status--error">{t('imageTune.failed')}</div>}
      </div>
      <div className="tune-tile__caption">
        <div className="tune-tile__caption-text">
          <strong className="tune-tile__title">{tile.title}</strong>
          <span className="tune-tile__details">{tile.details}</span>
        </div>
        {selectable && (
          <button
            type="button"
            className={`convert-dialog__button convert-dialog__button--icon tune-tile__choose${selected ? ' tune-tile__choose--on' : ''}`}
            onClick={onSelect}
            aria-pressed={selected}
            aria-label={t('imageTune.choose')}
            title={t('imageTune.choose')}
          >
            <Check size={14} />
          </button>
        )}
      </div>
    </div>
  )
}
