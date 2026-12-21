import {
  Check, Columns2, Cpu, GripVertical, LayoutGrid, Maximize2, Minimize2, Pause, Play, Repeat, RotateCcw, Server, Timer,
} from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatSize, type DurationUnitLabels } from '../utils/format'
import { computeSyncCorrection } from '../utils/syncedPlayback'
import { formatClipTime } from '../utils/tunePreviewTiming'
import {
  clampViewport,
  computeVideoRect,
  DEFAULT_VIEWPORT,
  panBy,
  zoomAt,
  type Size,
  type TuneFit,
  type TuneViewport,
} from '../utils/tuneViewport'
import './TunePreviewCompare.css'

export interface TuneTileData {
  key: string
  title: string
  /** Playable URL, or null while the clip is still being encoded. */
  src: string | null
  /** Seconds into `src` where the compared fragment starts (the original plays the whole file). */
  offset: number
  state: 'pending' | 'encoding' | 'ready' | 'failed'
  progress: number | null
  message: string | null
  /** File size shown under the player: the real size for the original, the extrapolated whole-file size for a variant. */
  sizeBytes: number | null
  sizeIsEstimate: boolean
  /** Size relative to the original (1 = same), for variants. */
  sizeRatio: number | null
  /** How long this fragment took to encode, seconds; null for the untouched original or while unfinished. */
  encodeSeconds: number | null
  /** Remote worker that encoded the fragment; null = this backend. */
  workerName: string | null
  isOriginal: boolean
}

export type TuneLayout = 'row' | 'grid' | 'strips'

interface TunePreviewCompareProps {
  tiles: TuneTileData[]
  /** Length of the compared fragment, seconds. */
  duration: number
  maximized: boolean
  onToggleMaximize: () => void
}

interface Geometry {
  tile: Size
  video: Size
  fit: TuneFit
}

function formatTime(seconds: number): string {
  const safe = Math.max(0, seconds)
  const minutes = Math.floor(safe / 60)
  return `${minutes}:${(safe - minutes * 60).toFixed(1).padStart(4, '0')}`
}

function columnCount(layout: TuneLayout, count: number): number {
  if (layout === 'grid') return Math.max(1, Math.ceil(Math.sqrt(count)))
  return Math.max(1, count)
}

export function TunePreviewCompare({ tiles, duration, maximized, onToggleMaximize }: TunePreviewCompareProps) {
  const { t } = useTranslation()
  const [layout, setLayout] = useState<TuneLayout>('row')
  const [viewport, setViewport] = useState<TuneViewport>(DEFAULT_VIEWPORT)
  const [loop, setLoop] = useState(true)
  const [position, setPosition] = useState(0)
  const [playingKeys, setPlayingKeys] = useState<Set<string>>(new Set())
  const [selectedKey, setSelectedKey] = useState<string | null>(null)

  const videos = useRef(new Map<string, HTMLVideoElement>())
  const syncActive = useRef(false)
  const loopRef = useRef(loop)
  const tilesRef = useRef(tiles)
  const durationRef = useRef(duration)
  useEffect(() => {
    loopRef.current = loop
    tilesRef.current = tiles
    durationRef.current = duration
  })

  const fit: TuneFit = layout === 'strips' ? 'cover' : 'contain'

  const readyTiles = useCallback(() => tilesRef.current.filter((tile) => tile.state === 'ready' && tile.src), [])

  const registerVideo = useCallback((key: string, element: HTMLVideoElement | null) => {
    if (element) videos.current.set(key, element)
    else videos.current.delete(key)
  }, [])

  const seekAll = useCallback(
    (time: number) => {
      for (const tile of readyTiles()) {
        const video = videos.current.get(tile.key)
        if (video) video.currentTime = Math.max(0, time + tile.offset)
      }
      setPosition(time)
    },
    [readyTiles],
  )

  const pauseAll = useCallback(() => {
    syncActive.current = false
    for (const video of videos.current.values()) video.pause()
  }, [])

  const playAll = useCallback(() => {
    const ready = readyTiles()
    if (ready.length === 0) return
    const start = durationRef.current > 0 && position >= durationRef.current - 0.1 ? 0 : position
    syncActive.current = true
    for (const tile of ready) {
      const video = videos.current.get(tile.key)
      if (!video) continue
      video.currentTime = start + tile.offset
      video.playbackRate = 1
      void video.play().catch(() => undefined)
    }
  }, [position, readyTiles])

  // Sync loop: the first ready variant (the original may stream slowly over
  // the network) is the master clock; everyone else is nudged towards it.
  useEffect(() => {
    let frame = 0
    let lastUi = 0
    const tick = (now: number) => {
      frame = requestAnimationFrame(tick)
      if (!syncActive.current) return
      const ready = readyTiles()
      const master = ready.find((tile) => !tile.isOriginal) ?? ready[0]
      const masterVideo = master ? videos.current.get(master.key) : undefined
      if (!master || !masterVideo) return

      const time = masterVideo.currentTime - master.offset
      const end = master.isOriginal
        ? durationRef.current
        : Math.min(durationRef.current, masterVideo.duration || durationRef.current)
      if (masterVideo.ended || time >= end - 0.03) {
        if (loopRef.current) {
          for (const tile of ready) {
            const video = videos.current.get(tile.key)
            if (video) video.currentTime = tile.offset
          }
        } else {
          syncActive.current = false
          for (const video of videos.current.values()) video.pause()
          setPosition(end)
        }
        return
      }
      for (const tile of ready) {
        if (tile === master) continue
        const video = videos.current.get(tile.key)
        if (!video || video.paused) continue
        const fix = computeSyncCorrection(time, video.currentTime, tile.offset)
        if ('seekTo' in fix) video.currentTime = fix.seekTo
        else if (video.playbackRate !== fix.rate) video.playbackRate = fix.rate
      }
      if (now - lastUi > 100) {
        lastUi = now
        setPosition(time)
      }
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [readyTiles])

  const markPlaying = useCallback((key: string, playing: boolean) => {
    setPlayingKeys((current) => {
      if (current.has(key) === playing) return current
      const next = new Set(current)
      if (playing) next.add(key)
      else next.delete(key)
      return next
    })
  }, [])

  function toggleTile(key: string) {
    const video = videos.current.get(key)
    if (!video) return
    syncActive.current = false
    if (video.paused) {
      video.playbackRate = 1
      void video.play().catch(() => undefined)
    } else {
      video.pause()
    }
  }

  const anyPlaying = playingKeys.size > 0
  const readyCount = tiles.filter((tile) => tile.state === 'ready').length
  const gridStyle = { gridTemplateColumns: `repeat(${columnCount(layout, tiles.length)}, minmax(0, 1fr))` }

  return (
    <div className={`tune-compare${maximized ? ' tune-compare--maximized' : ''}`}>
      <div className="tune-compare__toolbar">
        <button
          type="button"
          className="convert-dialog__button convert-dialog__button--primary"
          onClick={anyPlaying ? pauseAll : playAll}
          disabled={readyCount === 0}
        >
          {anyPlaying ? <Pause size={14} /> : <Play size={14} />}{' '}
          {anyPlaying ? t('tunePreview.pauseAll') : t('tunePreview.playAll')}
        </button>
        <input
          type="range"
          className="tune-compare__seek"
          min={0}
          max={duration}
          step={0.05}
          value={Math.min(position, duration)}
          disabled={readyCount === 0}
          aria-label={t('tunePreview.seek')}
          onChange={(event) => seekAll(Number(event.target.value))}
        />
        <span className="tune-compare__time">
          {formatTime(position)} / {formatTime(duration)}
        </span>
        <button
          type="button"
          className={`convert-dialog__button convert-dialog__button--icon${loop ? ' tune-compare__toggle--on' : ''}`}
          onClick={() => setLoop((value) => !value)}
          aria-pressed={loop}
          aria-label={t('tunePreview.loop')}
          title={t('tunePreview.loop')}
        >
          <Repeat size={14} />
        </button>
        <span className="tune-compare__zoom">{Math.round(viewport.zoom * 100)}%</span>
        <button
          type="button"
          className="convert-dialog__button convert-dialog__button--icon"
          onClick={() => setViewport(DEFAULT_VIEWPORT)}
          disabled={viewport.zoom === 1 && viewport.cx === 0.5 && viewport.cy === 0.5}
          aria-label={t('tunePreview.resetZoom')}
          title={t('tunePreview.resetZoom')}
        >
          <RotateCcw size={14} />
        </button>
        <div className="tune-compare__layouts" role="group" aria-label={t('tunePreview.layout')}>
          {(
            [
              ['row', <Columns2 size={14} key="row" />],
              ['grid', <LayoutGrid size={14} key="grid" />],
              ['strips', <GripVertical size={14} key="strips" />],
            ] as const
          ).map(([id, icon]) => (
            <button
              key={id}
              type="button"
              className={`convert-dialog__button convert-dialog__button--icon${layout === id ? ' tune-compare__toggle--on' : ''}`}
              onClick={() => setLayout(id)}
              aria-pressed={layout === id}
              aria-label={t(`tunePreview.layout_${id}`)}
              title={t(`tunePreview.layout_${id}`)}
            >
              {icon}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="convert-dialog__button convert-dialog__button--icon"
          onClick={onToggleMaximize}
          aria-label={maximized ? t('tunePreview.exitFullscreen') : t('tunePreview.fullscreen')}
          title={maximized ? t('tunePreview.exitFullscreen') : t('tunePreview.fullscreen')}
        >
          {maximized ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </button>
      </div>

      <div className={`tune-compare__grid tune-compare__grid--${layout}`} style={gridStyle}>
        {tiles.map((tile) => (
          <TuneTile
            key={tile.key}
            tile={tile}
            fit={fit}
            viewport={viewport}
            selected={selectedKey === tile.key}
            playing={playingKeys.has(tile.key)}
            registerVideo={registerVideo}
            onPlayingChange={markPlaying}
            onToggle={() => toggleTile(tile.key)}
            onSelect={() => setSelectedKey((current) => (current === tile.key ? null : tile.key))}
            onZoom={(zoom, anchor, geometry) =>
              setViewport((vp) => zoomAt(vp, zoom, anchor, geometry.tile, geometry.video, geometry.fit))
            }
            onPan={(dx, dy, geometry) =>
              setViewport((vp) => panBy(vp, dx, dy, geometry.tile, geometry.video, geometry.fit))
            }
            onReset={() => setViewport(DEFAULT_VIEWPORT)}
            currentZoom={viewport.zoom}
          />
        ))}
      </div>
      <p className="convert-dialog__hint tune-compare__hint">{t('tunePreview.gestureHint')}</p>
    </div>
  )
}

interface TuneTileProps {
  tile: TuneTileData
  fit: TuneFit
  viewport: TuneViewport
  currentZoom: number
  selected: boolean
  playing: boolean
  registerVideo: (key: string, element: HTMLVideoElement | null) => void
  onPlayingChange: (key: string, playing: boolean) => void
  onToggle: () => void
  onSelect: () => void
  onZoom: (zoom: number, anchor: { x: number; y: number }, geometry: Geometry) => void
  onPan: (dx: number, dy: number, geometry: Geometry) => void
  onReset: () => void
}

function TuneTile({
  tile, fit, viewport, currentZoom, selected, playing, registerVideo, onPlayingChange, onToggle, onSelect,
  onZoom, onPan, onReset,
}: TuneTileProps) {
  const { t } = useTranslation()
  const stageRef = useRef<HTMLDivElement>(null)
  const [stageSize, setStageSize] = useState<Size>({ w: 0, h: 0 })
  const [videoSize, setVideoSize] = useState<Size>({ w: 0, h: 0 })
  const [playbackError, setPlaybackError] = useState(false)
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

  const geometry: Geometry = { tile: stageSize, video: videoSize, fit }
  const geometryRef = useRef(geometry)
  const zoomRef = useRef(currentZoom)
  useEffect(() => {
    geometryRef.current = geometry
    zoomRef.current = currentZoom
  })

  // React's onWheel is passive, so the page would scroll while zooming.
  useEffect(() => {
    const element = stageRef.current
    if (!element) return
    const handler = (event: WheelEvent) => {
      if (!geometryRef.current.video.w) return
      event.preventDefault()
      const rect = element.getBoundingClientRect()
      onZoom(zoomRef.current * Math.exp(-event.deltaY * 0.0015), {
        x: event.clientX - rect.left,
        y: event.clientY - rect.top,
      }, geometryRef.current)
    }
    element.addEventListener('wheel', handler, { passive: false })
    return () => element.removeEventListener('wheel', handler)
  }, [onZoom])

  const rect =
    videoSize.w > 0 && stageSize.w > 0
      ? computeVideoRect(viewport, stageSize, videoSize, fit)
      : null
  const clampedZoom = rect ? clampViewport(viewport, stageSize, videoSize, fit).zoom : 1

  const sizeText = tile.sizeBytes
    ? `${tile.sizeIsEstimate ? '≈ ' : ''}${formatSize(tile.sizeBytes)}${
        tile.sizeRatio !== null ? ` (${tile.sizeRatio <= 1 ? '−' : '+'}${Math.abs(Math.round((1 - tile.sizeRatio) * 100))}%)` : ''
      }`
    : null
  const details = [videoSize.w > 0 ? `${videoSize.w}×${videoSize.h}` : null, sizeText].filter(Boolean)

  // Encode time of this fragment, right after the size and its percentage.
  const units: DurationUnitLabels = {
    day: t('jobs.unitShort.day'),
    hour: t('jobs.unitShort.hour'),
    minute: t('jobs.unitShort.minute'),
    second: t('jobs.unitShort.second'),
  }
  const timing =
    tile.encodeSeconds !== null ? (
      <span
        className="tune-tile__timing"
        title={
          tile.workerName
            ? t('tunePreview.encodedOnWorker', { name: tile.workerName })
            : t('tunePreview.encodedLocally')
        }
      >
        <Timer size={11} /> {formatClipTime(tile.encodeSeconds, units)}{' '}
        {tile.workerName ? <Server size={11} /> : <Cpu size={11} />}
      </span>
    ) : null

  let status: string | null = null
  if (tile.state === 'failed') status = tile.message || t('tunePreview.failed')
  else if (tile.state === 'encoding') status = t('tunePreview.encoding', { pct: Math.round(tile.progress ?? 0) })
  else if (tile.state === 'pending') status = t('tunePreview.waiting')
  else if (playbackError) status = t('tunePreview.cannotPlay')

  return (
    <div className={`tune-tile${selected ? ' tune-tile--selected' : ''}`} data-tile={tile.key}>
      <div
        ref={stageRef}
        className={`tune-tile__stage${clampedZoom > 1 || fit === 'cover' ? ' tune-tile__stage--pannable' : ''}`}
        onPointerDown={(event) => {
          if (!rect) return
          event.currentTarget.setPointerCapture(event.pointerId)
          drag.current = { x: event.clientX, y: event.clientY }
        }}
        onPointerMove={(event) => {
          if (!drag.current) return
          const dx = event.clientX - drag.current.x
          const dy = event.clientY - drag.current.y
          drag.current = { x: event.clientX, y: event.clientY }
          onPan(dx, dy, geometry)
        }}
        onPointerUp={() => {
          drag.current = null
        }}
        onPointerCancel={() => {
          drag.current = null
        }}
        onDoubleClick={onReset}
      >
        {tile.src && tile.state === 'ready' && (
          <video
            ref={(element) => registerVideo(tile.key, element)}
            className="tune-tile__video"
            style={
              rect
                ? { width: rect.width, height: rect.height, left: rect.left, top: rect.top }
                : { visibility: 'hidden' }
            }
            src={tile.src}
            muted
            playsInline
            preload="auto"
            disablePictureInPicture
            onLoadedMetadata={(event) => {
              const video = event.currentTarget
              setVideoSize({ w: video.videoWidth, h: video.videoHeight })
              video.currentTime = tile.offset
            }}
            onPlay={() => onPlayingChange(tile.key, true)}
            onPause={() => onPlayingChange(tile.key, false)}
            onEnded={() => onPlayingChange(tile.key, false)}
            onError={() => setPlaybackError(true)}
          />
        )}
        {/* Replaces the caption under the clip while the comparison is maximized (CSS toggles which one shows). */}
        <div className="tune-tile__label">
          <strong>{tile.title}</strong>
          {(details.length > 0 || timing) && (
            <span>
              {details.join(' · ')}
              {details.length > 0 && timing && ' · '}
              {timing}
            </span>
          )}
        </div>
        {status && (
          <div className={`tune-tile__status${tile.state === 'failed' || playbackError ? ' tune-tile__status--error' : ''}`}>
            {status}
            {tile.state === 'encoding' && (
              <div className="tune-tile__bar">
                <div className="tune-tile__bar-fill" style={{ width: `${Math.min(100, tile.progress ?? 0)}%` }} />
              </div>
            )}
          </div>
        )}
      </div>
      <div className="tune-tile__caption">
        <div className="tune-tile__caption-text">
          <strong className="tune-tile__title">{tile.title}</strong>
          {(details.length > 0 || timing) && (
            <span className="tune-tile__details">
              <span title={tile.sizeIsEstimate ? t('tunePreview.estimateTitle') : undefined}>{details.join(' · ')}</span>
              {details.length > 0 && timing && ' · '}
              {timing}
            </span>
          )}
        </div>
        <button
          type="button"
          className="convert-dialog__button convert-dialog__button--icon"
          onClick={onToggle}
          disabled={tile.state !== 'ready'}
          aria-label={playing ? t('tunePreview.pauseTile') : t('tunePreview.playTile')}
          title={playing ? t('tunePreview.pauseTile') : t('tunePreview.playTile')}
        >
          {playing ? <Pause size={14} /> : <Play size={14} />}
        </button>
        <button
          type="button"
          className={`convert-dialog__button convert-dialog__button--icon tune-tile__choose${selected ? ' tune-tile__choose--on' : ''}`}
          onClick={onSelect}
          aria-pressed={selected}
          aria-label={t('tunePreview.choose')}
          title={t('tunePreview.choose')}
        >
          <Check size={14} />
        </button>
      </div>
    </div>
  )
}
