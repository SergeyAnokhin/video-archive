import { Check, Columns2, Film, Loader2, ScanSearch, Star, Trash2, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { tryApi } from '../api/client'
import { useJobs } from '../context/JobsContext'
import { useEscapeClose } from '../hooks/useEscapeClose'
import type { JobSummary } from '../types/api'
import {
  biggerResolution,
  biggerSize,
  pairKey,
  recommendKeep,
  visiblePairs,
  withoutFiles,
  type DuplicatePair,
  type DuplicateSide,
  type DuplicatesResponse,
  type Side,
} from '../utils/duplicates'
import { basename, dirname, formatDuration, formatSize } from '../utils/format'
import { isTypingTarget, matchesHotkey, withHotkey } from '../utils/hotkeys'
import { fileCollageUrl, fileGifUrl } from '../utils/previewUrl'
import { DuplicateCompareModal } from './DuplicateCompareModal'
import './DuplicatesView.css'

const PAGE_SIZE = 50
const MIN_SIMILARITY = 70
const DEFAULT_SIMILARITY = 85

interface DuplicatesViewProps {
  /** The folder open in the library (the "this folder" search scope). */
  path: string
  onClose: () => void
}

export function DuplicatesView({ path, onClose }: DuplicatesViewProps) {
  const { t } = useTranslation()
  const { jobs, jobItemsById, refresh } = useJobs()
  const [data, setData] = useState<DuplicatesResponse | null>(null)
  const [scope, setScope] = useState<'folder' | 'all'>(path ? 'folder' : 'all')
  const [kinds, setKinds] = useState({ video: true, image: true })
  const [minSimilarity, setMinSimilarity] = useState(DEFAULT_SIMILARITY)
  const [limit, setLimit] = useState(PAGE_SIZE)
  const [jobId, setJobId] = useState<string | null>(null)
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null)
  const [busyIds, setBusyIds] = useState<Set<string>>(new Set())
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const [comparing, setComparing] = useState<DuplicatePair | null>(null)
  const rowRefs = useRef(new Map<string, HTMLDivElement>())
  useEscapeClose(onClose)

  async function load() {
    const loaded = await tryApi<DuplicatesResponse>('/api/duplicates')
    if (loaded) {
      setData(loaded)
    }
  }

  // First paint: the last result, and a search that is already running.
  useEffect(() => {
    void load()
  }, [])
  const mountedJobs = useRef(jobs)
  useEffect(() => {
    const running = mountedJobs.current.find(
      (job) => job.job_type === 'duplicates' && (job.status === 'running' || job.status === 'queued'),
    )
    if (running) {
      setJobId(running.id)
    }
  }, [])

  const job: JobSummary | null = jobId ? (jobs.find((candidate) => candidate.id === jobId) ?? null) : null
  const searching = job !== null && (job.status === 'queued' || job.status === 'running')
  const finishedStatus = job?.status
  useEffect(() => {
    if (!jobId || !finishedStatus) {
      return
    }
    if (finishedStatus === 'completed') {
      void load()
      setMessage(null)
      setJobId(null)
    } else if (finishedStatus === 'failed' || finishedStatus === 'cancelled') {
      setMessage({ text: job?.summary_message ?? t('duplicates.jobFailed'), error: finishedStatus === 'failed' })
      setJobId(null)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, finishedStatus])

  async function startSearch() {
    const selectedKinds = (['video', 'image'] as const).filter((kind) => kinds[kind])
    if (selectedKinds.length === 0 || searching) {
      return
    }
    setMessage(null)
    const started = await tryApi<JobSummary>('/api/jobs/duplicates', {
      method: 'POST',
      body: { path: scope === 'folder' ? path : '', kinds: selectedKinds },
    })
    if (started) {
      setJobId(started.id)
      void refresh()
    } else {
      setMessage({ text: t('duplicates.startFailed'), error: true })
    }
  }

  const pairs = useMemo(() => visiblePairs(data?.pairs ?? [], minSimilarity), [data, minSimilarity])
  const shown = pairs.slice(0, limit)
  const selectedIndex = Math.max(
    0,
    shown.findIndex((pair) => pairKey(pair) === selectedKey),
  )
  const selected = shown[selectedIndex] ?? null

  async function trash(fileId: string) {
    if (busyIds.has(fileId)) {
      return
    }
    setBusyIds((ids) => new Set(ids).add(fileId))
    const result = await tryApi(`/api/files/${fileId}`, { method: 'DELETE' })
    setBusyIds((ids) => {
      const next = new Set(ids)
      next.delete(fileId)
      return next
    })
    if (result === null) {
      setMessage({ text: t('duplicates.trashFailed'), error: true })
      return
    }
    setData((current) => (current ? { ...current, pairs: withoutFiles(current.pairs, [fileId]) } : current))
    setComparing(null)
  }

  async function dismiss(pair: DuplicatePair) {
    const result = await tryApi('/api/duplicates/dismiss', {
      method: 'POST',
      body: { file_a_id: pair.a.id, file_b_id: pair.b.id },
    })
    if (result !== null) {
      setData((current) =>
        current ? { ...current, pairs: current.pairs.filter((candidate) => pairKey(candidate) !== pairKey(pair)) } : current,
      )
      setComparing(null)
    }
  }

  // Keyboard: arrows walk the pairs, Shift+←/→ trash the left/right copy, Del
  // trashes the one that is not recommended, N = not a duplicate, Enter compares.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || comparing || isTypingTarget(event.target) || shown.length === 0) {
        return
      }
      const move = (delta: number) => {
        event.preventDefault()
        const next = shown[Math.min(shown.length - 1, Math.max(0, selectedIndex + delta))]
        setSelectedKey(pairKey(next))
        rowRefs.current.get(pairKey(next))?.scrollIntoView({ block: 'nearest' })
      }
      if (event.code === 'ArrowDown' && !event.shiftKey && !event.altKey && !event.ctrlKey) {
        move(1)
      } else if (event.code === 'ArrowUp' && !event.shiftKey && !event.altKey && !event.ctrlKey) {
        move(-1)
      } else if (!selected) {
        return
      } else if (matchesHotkey(event, 'trashLeft')) {
        event.preventDefault()
        void trash(selected.a.id)
      } else if (matchesHotkey(event, 'trashRight')) {
        event.preventDefault()
        void trash(selected.b.id)
      } else if (matchesHotkey(event, 'delete')) {
        const keep = recommendKeep(selected)
        if (keep) {
          event.preventDefault()
          void trash(keep === 'a' ? selected.b.id : selected.a.id)
        }
      } else if (matchesHotkey(event, 'notDuplicate')) {
        event.preventDefault()
        void dismiss(selected)
      } else if (matchesHotkey(event, 'open')) {
        event.preventDefault()
        setComparing(selected)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  })

  const progressItem = job ? (jobItemsById[job.id] ?? []).find((item) => item.status === 'running') : undefined
  const folderName = path ? basename(path) : ''
  const run = data?.run ?? null

  return createPortal(
    <div className="duplicates-overlay" role="dialog" aria-modal="true" aria-label={t('duplicates.title')}>
      <div className="duplicates">
        <header className="duplicates__header">
          <h2 className="duplicates__title">{t('duplicates.title')}</h2>
          <button
            type="button"
            className="duplicates__icon-btn"
            aria-label={t('duplicates.close')}
            title={withHotkey(t('duplicates.close'), 'close')}
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </header>

        <div className="duplicates__controls">
          {path && (
            <label className="duplicates__option">
              <select value={scope} onChange={(event) => setScope(event.target.value as 'folder' | 'all')} disabled={searching}>
                <option value="folder">{t('duplicates.scopeFolder', { name: folderName })}</option>
                <option value="all">{t('duplicates.scopeAll')}</option>
              </select>
            </label>
          )}
          <label className="duplicates__option">
            <input
              type="checkbox"
              checked={kinds.video}
              onChange={(event) => setKinds({ ...kinds, video: event.target.checked })}
              disabled={searching}
            />
            {t('duplicates.kindVideo')}
          </label>
          <label className="duplicates__option">
            <input
              type="checkbox"
              checked={kinds.image}
              onChange={(event) => setKinds({ ...kinds, image: event.target.checked })}
              disabled={searching}
            />
            {t('duplicates.kindImage')}
          </label>
          <button
            type="button"
            className="duplicates__find"
            onClick={() => void startSearch()}
            disabled={searching || (!kinds.video && !kinds.image)}
            title={t('duplicates.findHint')}
          >
            {searching ? <Loader2 size={14} className="duplicates__spin" /> : <ScanSearch size={14} />}
            {run ? t('duplicates.findAgain') : t('duplicates.find')}
          </button>

          <label className="duplicates__slider" title={t('duplicates.similarityHint')}>
            <span>{t('duplicates.similarityFrom', { value: minSimilarity })}</span>
            <input
              type="range"
              min={MIN_SIMILARITY}
              max={100}
              step={1}
              value={minSimilarity}
              onChange={(event) => {
                setMinSimilarity(Number(event.target.value))
                setLimit(PAGE_SIZE)
              }}
            />
          </label>
        </div>

        {searching && (
          <div className="duplicates__progress" role="status">
            <div className="duplicates__progress-text">
              {progressItem?.step_name === 'compare' || (job && !progressItem)
                ? t('duplicates.phaseCompare')
                : t('duplicates.phaseSignatures', { message: progressItem?.message ?? '' })}
            </div>
            <div className="duplicates__progress-bar">
              <div style={{ width: `${progressItem?.progress_pct ?? 0}%` }} />
            </div>
          </div>
        )}
        {message && (
          <p className={`duplicates__message${message.error ? ' duplicates__message--error' : ''}`}>{message.text}</p>
        )}

        {run && !searching && (
          <p className="duplicates__summary">
            {t('duplicates.summary', {
              pairs: pairs.length,
              files: run.compared_files,
              scope: run.scope_path ? basename(run.scope_path) : t('duplicates.scopeAll'),
            })}
            {run.skipped_without_signature > 0 && (
              <span className="duplicates__skipped">
                {' '}
                · {t('duplicates.skipped', { count: run.skipped_without_signature })}
              </span>
            )}
          </p>
        )}

        <div className="duplicates__list">
          {!run && !searching && <p className="duplicates__empty">{t('duplicates.intro')}</p>}
          {run && !searching && pairs.length === 0 && <p className="duplicates__empty">{t('duplicates.empty')}</p>}
          {shown.map((pair) => (
            <div
              key={pairKey(pair)}
              ref={(element) => {
                if (element) rowRefs.current.set(pairKey(pair), element)
                else rowRefs.current.delete(pairKey(pair))
              }}
              className={`duplicates__row${pair === selected ? ' duplicates__row--selected' : ''}`}
              onClick={() => setSelectedKey(pairKey(pair))}
            >
              <SideCard
                pair={pair}
                side="a"
                busy={busyIds.has(pair.a.id)}
                onTrash={() => void trash(pair.a.id)}
                onOpen={() => setComparing(pair)}
              />
              <div className="duplicates__middle">
                <span className="duplicates__percent" title={t('duplicates.similarityValueHint')}>
                  {pair.similarity}%
                </span>
                {pair.exact && <span className="duplicates__exact">{t('duplicates.exact')}</span>}
                <button
                  type="button"
                  className="duplicates__small-btn"
                  title={withHotkey(t('duplicates.compareHint'), 'open')}
                  onClick={() => setComparing(pair)}
                >
                  <Columns2 size={14} /> {t('duplicates.compare')}
                </button>
                <button
                  type="button"
                  className="duplicates__small-btn"
                  title={withHotkey(t('duplicates.notDuplicateHint'), 'notDuplicate')}
                  onClick={() => void dismiss(pair)}
                >
                  <Check size={14} /> {t('duplicates.notDuplicate')}
                </button>
              </div>
              <SideCard
                pair={pair}
                side="b"
                busy={busyIds.has(pair.b.id)}
                onTrash={() => void trash(pair.b.id)}
                onOpen={() => setComparing(pair)}
              />
            </div>
          ))}
          {pairs.length > shown.length && (
            <button type="button" className="duplicates__more" onClick={() => setLimit((value) => value + PAGE_SIZE)}>
              {t('duplicates.showMore', { count: pairs.length - shown.length })}
            </button>
          )}
        </div>

        <footer className="duplicates__footer">{t('duplicates.keys')}</footer>
      </div>

      {comparing && (
        <DuplicateCompareModal
          pair={comparing}
          onClose={() => setComparing(null)}
          onTrash={(fileId) => void trash(fileId)}
          onNotDuplicate={() => void dismiss(comparing)}
        />
      )}
    </div>,
    document.body,
  )
}

interface SideCardProps {
  pair: DuplicatePair
  side: Side
  busy: boolean
  onTrash: () => void
  onOpen: () => void
}

function Thumbnail({ file }: { file: DuplicateSide }) {
  const [broken, setBroken] = useState(0)
  if (file.kind === 'image') {
    return <img src={`/api/files/${file.id}/stream`} alt="" className="duplicates__thumb-img" loading="lazy" />
  }
  if (!file.has_preview_asset || broken >= 2) {
    return <Film size={36} />
  }
  return (
    <img
      src={broken === 0 ? fileGifUrl(file) : fileCollageUrl(file)}
      alt=""
      className="duplicates__thumb-img"
      loading="lazy"
      onError={() => setBroken((value) => value + 1)}
    />
  )
}

function SideCard({ pair, side, busy, onTrash, onOpen }: SideCardProps) {
  const { t } = useTranslation()
  const file = pair[side]
  const keep = recommendKeep(pair) === side
  const sizeWins = biggerSize(pair) === side
  const resolutionWins = biggerResolution(pair) === side
  const na = t('library.mediaInfoUnavailable')
  const folder = dirname(file.relative_path)

  return (
    <section className={`duplicates__card${keep ? ' duplicates__card--keep' : ''}`}>
      <button type="button" className="duplicates__thumb" onClick={onOpen} title={file.relative_path}>
        <Thumbnail file={file} />
      </button>
      <div className="duplicates__badges">
        {keep && <span className="duplicates__badge duplicates__badge--keep">{t('duplicates.keep')}</span>}
        {file.in_favorite && (
          <span className="duplicates__badge duplicates__badge--star" title={t('duplicates.inFavorite')}>
            <Star size={12} fill="currentColor" /> {t('duplicates.inFavoriteShort')}
          </span>
        )}
      </div>
      <p className="duplicates__name" title={file.relative_path}>
        {file.file_name}
      </p>
      <p className="duplicates__folder" title={folder}>
        {folder || t('library.root')}
      </p>
      <dl className="duplicates__fields">
        <div className={sizeWins ? 'duplicates__field--better' : ''}>
          <dt>{t('library.mediaInfoSize')}</dt>
          <dd>{file.size_bytes !== null ? formatSize(file.size_bytes) : na}</dd>
        </div>
        <div className={resolutionWins ? 'duplicates__field--better' : ''}>
          <dt>{t('library.mediaInfoResolution')}</dt>
          <dd>{file.width && file.height ? `${file.width}×${file.height}` : na}</dd>
        </div>
        {file.kind === 'video' && (
          <div>
            <dt>{t('library.mediaInfoDuration')}</dt>
            <dd>{file.duration_seconds ? formatDuration(file.duration_seconds) : na}</dd>
          </div>
        )}
      </dl>
      <button
        type="button"
        className="duplicates__trash"
        onClick={onTrash}
        disabled={busy}
        title={withHotkey(t('duplicates.trashHint'), side === 'a' ? 'trashLeft' : 'trashRight')}
      >
        {busy ? <Loader2 size={14} className="duplicates__spin" /> : <Trash2 size={14} />} {t('duplicates.trash')}
      </button>
    </section>
  )
}
