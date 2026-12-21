import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  Eraser,
  FileVideo,
  FolderSearch,
  Hourglass,
  Layers,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  ScrollText,
  Timer,
  Trash2,
  X,
  XCircle,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { tryApi } from '../api/client'
import { useJobs } from '../context/JobsContext'
import type { JobItem, JobStatus, JobSummary, PerformanceSettings } from '../types/api'
import { estimateEtaSeconds, type ProgressSample } from '../utils/eta'
import { basename, dirname, formatElapsed, formatElapsedCompact, type DurationUnitLabels } from '../utils/format'
import { BatchSubmissionsModal } from './BatchSubmissionsModal'
import { LogViewerModal } from './LogViewerModal'
import './JobsModal.css'

interface JobsModalProps {
  onClose: () => void
  onNavigate?: (path: string) => void
}

const SECTION_ORDER: JobStatus[] = ['running', 'paused', 'queued', 'failed', 'cancelled', 'completed']
const EMPTY_ITEMS: JobItem[] = []
const DONE_ITEM_STATUSES = new Set(['completed', 'failed', 'skipped', 'cancelled'])
// Fallback until Settings -> Performance's `eta_window_minutes` loads (or for
// a backend that hasn't picked up that field yet); matches the field's own
// backend default (`performance_settings.DEFAULT_ETA_WINDOW_MINUTES`).
const DEFAULT_ETA_WINDOW_MS = 5 * 60 * 1000

// Mirrors `PAUSABLE_JOB_TYPES` in `backend/app/jobs/service.py`: only job
// types with a per-item loop can honor a pause request between items --
// `optimize_db`/`backup`/`restore` run one atomic action with no checkpoint.
const PAUSABLE_JOB_TYPES = new Set([
  'rescan',
  'rescan_with_media_info',
  'convert',
  'embed_metadata',
  'preview',
  'tag',
  'cleanup',
  'split_by_date',
])

// Prefer an icon over a text label for status (per CLAUDE.md UI conventions):
// the shape + color read at a glance, the full word is still available via `title` on hover.
const STATUS_ICON: Record<JobStatus, LucideIcon> = {
  queued: Clock,
  running: Loader2,
  paused: Pause,
  completed: CheckCircle2,
  failed: XCircle,
  cancelled: Ban,
}

export function JobsModal({ onClose, onNavigate }: JobsModalProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const { jobs, jobItemsById, refresh } = useJobs()
  const [logJobId, setLogJobId] = useState<string | null>(null)
  const [busyJobId, setBusyJobId] = useState<string | null>(null)
  const [showBatchSubmissions, setShowBatchSubmissions] = useState(false)
  const [etaWindowMs, setEtaWindowMs] = useState(DEFAULT_ETA_WINDOW_MS)

  useEffect(() => {
    void (async () => {
      const settings = await tryApi<PerformanceSettings>('/api/performance-settings')
      if (settings) setEtaWindowMs(settings.eta_window_minutes * 60 * 1000)
    })()
  }, [])

  async function handleCancel(jobId: string) {
    setBusyJobId(jobId)
    try {
      await tryApi(`/api/jobs/${jobId}/cancel`, { method: 'POST' })
      await refresh()
    } finally {
      setBusyJobId(null)
    }
  }

  async function handlePause(jobId: string) {
    setBusyJobId(jobId)
    try {
      await tryApi(`/api/jobs/${jobId}/pause`, { method: 'POST' })
      await refresh()
    } finally {
      setBusyJobId(null)
    }
  }

  async function handleResume(jobId: string) {
    setBusyJobId(jobId)
    try {
      await tryApi(`/api/jobs/${jobId}/resume`, { method: 'POST' })
      await refresh()
    } finally {
      setBusyJobId(null)
    }
  }

  async function handleRestart(jobId: string) {
    setBusyJobId(jobId)
    try {
      await tryApi(`/api/jobs/${jobId}/restart`, { method: 'POST' })
      await refresh()
    } finally {
      setBusyJobId(null)
    }
  }

  async function handleRemove(jobId: string) {
    setBusyJobId(jobId)
    try {
      await tryApi(`/api/jobs/${jobId}`, { method: 'DELETE' })
      await refresh()
    } finally {
      setBusyJobId(null)
    }
  }

  async function handleClearFinished() {
    await tryApi('/api/jobs', { method: 'DELETE' })
    await refresh()
  }

  function handleNavigate(path: string) {
    onNavigate?.(path)
    onClose()
  }

  const hasFinished = jobs.some(
    (job) => job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled',
  )

  return (
    <div className="jobs-modal-overlay" onClick={onClose}>
      <div
        className="jobs-modal"
        role="dialog"
        aria-modal="true"
        aria-label={t('jobs.title')}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="jobs-modal__header">
          <h2 className="jobs-modal__title">{t('jobs.title')}</h2>
          <div className="jobs-modal__header-actions">
            <button
              type="button"
              className="jobs-modal__icon-btn"
              aria-label={t('batchSubmissions.title')}
              title={t('batchSubmissions.title')}
              onClick={() => setShowBatchSubmissions(true)}
            >
              <Layers size={18} />
            </button>
            <button
              type="button"
              className="jobs-modal__icon-btn"
              aria-label={t('logs.title')}
              title={t('logs.title')}
              onClick={() => setLogJobId('')}
            >
              <ScrollText size={18} />
            </button>
            <button
              type="button"
              className="jobs-modal__close"
              aria-label={t('jobs.close')}
              onClick={onClose}
            >
              <X size={18} />
            </button>
          </div>
        </div>

        {jobs.length === 0 && <p className="jobs-modal__empty">{t('jobs.empty')}</p>}

        {SECTION_ORDER.map((status) => {
          const sectionJobs = jobs.filter((job) => job.status === status)
          if (sectionJobs.length === 0) {
            return null
          }
          return (
            <section key={status} className="jobs-modal__section">
              <h3 className="jobs-modal__section-title">
                {t(`jobs.section.${status}`)} ({sectionJobs.length})
              </h3>
              <div className="jobs-modal__section-cards">
                {sectionJobs.map((job) => (
                  <JobRow
                    key={job.id}
                    job={job}
                    items={jobItemsById[job.id] ?? EMPTY_ITEMS}
                    busy={busyJobId === job.id}
                    onCancel={() => handleCancel(job.id)}
                    onPause={() => handlePause(job.id)}
                    onResume={() => handleResume(job.id)}
                    onRestart={() => handleRestart(job.id)}
                    onRemove={() => handleRemove(job.id)}
                    onViewLog={() => setLogJobId(job.id)}
                    onNavigate={onNavigate ? handleNavigate : undefined}
                    etaWindowMs={etaWindowMs}
                  />
                ))}
              </div>
            </section>
          )
        })}

        <div className="jobs-modal__footer">
          <button
            type="button"
            className="jobs-modal__option"
            onClick={handleClearFinished}
            disabled={!hasFinished}
          >
            <Eraser size={14} /> {t('jobs.clearFinished')}
          </button>
        </div>
      </div>

      {logJobId !== null && (
        <LogViewerModal onClose={() => setLogJobId(null)} initialJobId={logJobId || null} />
      )}
      {showBatchSubmissions && <BatchSubmissionsModal onClose={() => setShowBatchSubmissions(false)} />}
    </div>
  )
}

/** Tracks (time, done) samples for the last `windowMs` while running, so
 * `estimateEtaSeconds()` can extrapolate from the recent completion rate
 * instead of the average over the whole lifetime -- `windowMs` comes from
 * Settings -> Performance's `eta_window_minutes` (JobsModal fetches it once
 * and passes it down). `key` identifies what's being tracked (a job id, an
 * item id, ...) -- history resets when it changes. */
function useEtaSeconds(
  key: string,
  isRunning: boolean,
  done: number,
  total: number | null,
  windowMs: number,
): number | null {
  const historyRef = useRef<ProgressSample[]>([])
  const keyRef = useRef(key)

  if (keyRef.current !== key) {
    keyRef.current = key
    historyRef.current = []
  }

  useEffect(() => {
    if (!isRunning) return
    const now = Date.now()
    const history = historyRef.current
    const lastEntry = history[history.length - 1]
    if (!lastEntry || lastEntry.done !== done) {
      history.push({ time: now, done })
    }
    const cutoff = now - windowMs
    while (history.length > 1 && history[0].time < cutoff) {
      history.shift()
    }
  }, [isRunning, done, windowMs])

  if (!isRunning || total === null) return null
  return estimateEtaSeconds(historyRef.current, done, total)
}

/** Elapsed time since `startedAt`, refreshed every second while `live` is true. */
function useElapsedSeconds(startedAt: string | null, live: boolean): number | null {
  const [, setTick] = useState(0)

  useEffect(() => {
    if (!live) return
    const timer = window.setInterval(() => setTick((tick) => tick + 1), 1000)
    return () => window.clearInterval(timer)
  }, [live])

  if (!startedAt) return null
  return (Date.now() - new Date(startedAt).getTime()) / 1000
}

interface JobRowProps {
  job: JobSummary
  items: JobItem[]
  busy: boolean
  onCancel: () => void
  onPause: () => void
  onResume: () => void
  onRestart: () => void
  onRemove: () => void
  onViewLog: () => void
  onNavigate?: (path: string) => void
  etaWindowMs: number
}

function JobRow({
  job,
  items,
  busy,
  onCancel,
  onPause,
  onResume,
  onRestart,
  onRemove,
  onViewLog,
  onNavigate,
  etaWindowMs,
}: JobRowProps) {
  const { t } = useTranslation()
  const canCancel = job.status === 'queued' || job.status === 'running' || job.status === 'paused'
  const canPause =
    (job.status === 'queued' || job.status === 'running') && PAUSABLE_JOB_TYPES.has(job.job_type)
  const canResume = job.status === 'paused'
  const canRestart = job.status === 'failed' || job.status === 'cancelled'
  const canRemove = job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled'
  const isRunning = job.status === 'running'

  const units: DurationUnitLabels = {
    day: t('jobs.unit.day'),
    hour: t('jobs.unit.hour'),
    minute: t('jobs.unit.minute'),
    second: t('jobs.unit.second'),
  }
  const compactUnits: DurationUnitLabels = {
    day: t('jobs.unitShort.day'),
    hour: t('jobs.unitShort.hour'),
    minute: t('jobs.unitShort.minute'),
    second: t('jobs.unitShort.second'),
  }

  // The rescan folder-walk ("discover") item has its own progress bar and
  // is not one of the `total_items` files, so it never counts toward `done`.
  const done = items.filter(
    (item) => item.step_name !== 'discover' && DONE_ITEM_STATUSES.has(item.status),
  ).length
  const total = job.total_items
  const currentItem = isRunning
    ? [...items].reverse().find((item) => item.status === 'running')
    : undefined
  const isDiscovering = currentItem?.step_name === 'discover'
  const progressPct = total && total > 0 ? Math.min(100, Math.round((done / total) * 100)) : null

  const etaSeconds = useEtaSeconds(job.id, isRunning, done, total, etaWindowMs)
  const itemEtaSeconds = useEtaSeconds(
    currentItem?.id ?? '',
    isRunning && currentItem?.progress_pct != null,
    currentItem?.progress_pct ?? 0,
    100,
    etaWindowMs,
  )
  const runningElapsedSeconds = useElapsedSeconds(job.started_at, isRunning)

  const finishedElapsedSeconds =
    job.started_at && job.finished_at
      ? (new Date(job.finished_at).getTime() - new Date(job.started_at).getTime()) / 1000
      : null

  const finishedAtLabel = job.finished_at
    ? new Date(job.finished_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    : null

  const clickableForLog = job.status === 'running' || job.status === 'queued' || job.status === 'paused'
  // Interrupted-by-restart is still `status === 'failed'` (same Restart
  // button, same section) but gets its own icon/tooltip so it reads
  // differently from an ordinary failure like an ffmpeg error.
  const isInterrupted = job.status === 'failed' && job.interrupted
  const StatusIcon = isInterrupted ? AlertTriangle : STATUS_ICON[job.status]
  const statusLabel = isInterrupted ? t('jobs.interruptedTooltip') : t(`jobs.section.${job.status}`)

  // Post-V1, user request: never show a raw job/file id on the card -- a
  // file-scope job's `scope_label` (resolved server-side) or a
  // directory-scope job's `scope_ref` (already a relative directory path)
  // is shown instead, with the full path in a tooltip and a click that jumps
  // to the containing directory.
  const scopePath = job.scope_label ?? job.scope_ref
  const fileCount =
    (Array.isArray(job.parameters.file_ids) ? job.parameters.file_ids.length : 0) +
    (Array.isArray(job.parameters.directory_paths) ? job.parameters.directory_paths.length : 0)
  const scopeTargetDir = scopePath ? (job.scope_type === 'file' ? dirname(scopePath) : scopePath) : null

  return (
    <div
      className={`jobs-modal__card jobs-modal__card--${job.status}`}
      onClick={clickableForLog ? onViewLog : undefined}
      role={clickableForLog ? 'button' : undefined}
      tabIndex={clickableForLog ? 0 : undefined}
    >
      <div className="jobs-modal__card-header">
        <div className="jobs-modal__card-heading">
          <span
            className={`jobs-modal__status-icon jobs-modal__status-icon--${job.status}${
              isInterrupted ? ' jobs-modal__status-icon--interrupted' : ''
            }`}
            title={statusLabel}
            aria-label={statusLabel}
          >
            <StatusIcon size={14} />
          </span>
          <span className="jobs-modal__row-type">{t(`jobs.type.${job.job_type}`, job.job_type)}</span>
        </div>
        <div className="jobs-modal__row-actions" onClick={(event) => event.stopPropagation()}>
          <button
            type="button"
            className="jobs-modal__icon-btn"
            aria-label={t('logs.title')}
            title={t('logs.title')}
            onClick={onViewLog}
          >
            <ScrollText size={16} />
          </button>
          {canPause && (
            <button
              type="button"
              className="jobs-modal__icon-btn"
              aria-label={t('jobs.pause')}
              title={t('jobs.pause')}
              onClick={onPause}
              disabled={busy}
            >
              <Pause size={16} />
            </button>
          )}
          {canResume && (
            <button
              type="button"
              className="jobs-modal__icon-btn"
              aria-label={t('jobs.resume')}
              title={t('jobs.resume')}
              onClick={onResume}
              disabled={busy}
            >
              <Play size={16} />
            </button>
          )}
          {canCancel && (
            <button
              type="button"
              className="jobs-modal__icon-btn jobs-modal__icon-btn--danger"
              aria-label={t('jobs.cancel')}
              title={t('jobs.cancel')}
              onClick={onCancel}
              disabled={busy}
            >
              <X size={16} />
            </button>
          )}
          {canRestart && (
            <button
              type="button"
              className="jobs-modal__icon-btn"
              aria-label={t('jobs.restart')}
              title={t('jobs.restart')}
              onClick={onRestart}
              disabled={busy}
            >
              <RotateCcw size={16} />
            </button>
          )}
          {canRemove && (
            <button
              type="button"
              className="jobs-modal__icon-btn jobs-modal__icon-btn--danger"
              aria-label={t('jobs.remove')}
              title={t('jobs.remove')}
              onClick={onRemove}
              disabled={busy}
            >
              <Trash2 size={16} />
            </button>
          )}
        </div>
      </div>

      {scopePath && onNavigate && scopeTargetDir !== null ? (
        <button
          type="button"
          className="jobs-modal__row-scope jobs-modal__row-scope--link"
          title={scopePath}
          onClick={(event) => {
            event.stopPropagation()
            onNavigate(scopeTargetDir)
          }}
        >
          {basename(scopePath)}
        </button>
      ) : (
        <div className="jobs-modal__row-scope" title={scopePath ?? undefined}>
          {scopePath
            ? basename(scopePath)
            : job.scope_type === 'files'
              ? t('jobs.scopeSelectedFiles', { count: fileCount })
              : t('jobs.scopeWholeSource')}
        </div>
      )}

      {job.summary_message && <div className="jobs-modal__row-message">{job.summary_message}</div>}

      {job.failed_item_count > 0 && (
        <div className="jobs-modal__error-count">
          {t('jobs.progress.errors', { count: job.failed_item_count })}
        </div>
      )}

      {currentItem && isDiscovering && (
        <div
          className="jobs-modal__row-message jobs-modal__row-message--with-icon"
          title={currentItem.message ?? (currentItem.item_key || undefined)}
        >
          <FolderSearch size={12} className="jobs-modal__row-message-icon" aria-hidden="true" />
          <span className="jobs-modal__row-message-text">
            {t('jobs.progress.discovering', { message: currentItem.message ?? '…' })}
          </span>
        </div>
      )}

      {currentItem &&
        !isDiscovering &&
        (currentItem.item_key && onNavigate ? (
          <button
            type="button"
            className="jobs-modal__row-message jobs-modal__row-message--link jobs-modal__row-message--with-icon"
            title={currentItem.item_key}
            onClick={(event) => {
              event.stopPropagation()
              onNavigate(dirname(currentItem.item_key as string))
            }}
          >
            <FileVideo size={12} className="jobs-modal__row-message-icon" aria-hidden="true" />
            <span className="jobs-modal__row-message-text">
              {t('jobs.progress.current', { name: basename(currentItem.item_key) })}
            </span>
          </button>
        ) : (
          <div
            className="jobs-modal__row-message jobs-modal__row-message--with-icon"
            title={currentItem.item_key ?? undefined}
          >
            <FileVideo size={12} className="jobs-modal__row-message-icon" aria-hidden="true" />
            <span className="jobs-modal__row-message-text">
              {t('jobs.progress.current', {
                name: currentItem.item_key ? basename(currentItem.item_key) : (currentItem.file_id ?? '…'),
              })}
            </span>
          </div>
        ))}

      {isRunning && currentItem?.progress_pct != null && (
        <div className="jobs-modal__progress jobs-modal__progress--item">
          <div className="jobs-modal__progress-track">
            <div className="jobs-modal__progress-fill" style={{ width: `${currentItem.progress_pct}%` }} />
          </div>
          <span className="jobs-modal__progress-count">{Math.round(currentItem.progress_pct)}%</span>
          {itemEtaSeconds !== null && (
            <span
              className="jobs-modal__progress-eta"
              title={t(isDiscovering ? 'jobs.progress.discoverEta' : 'jobs.progress.itemEta', {
                time: formatElapsed(itemEtaSeconds, units),
              })}
            >
              <Hourglass size={12} /> {formatElapsedCompact(itemEtaSeconds, compactUnits)}
            </span>
          )}
        </div>
      )}

      {progressPct !== null && (isRunning || job.status === 'paused') && (
        <div className="jobs-modal__progress">
          <div className="jobs-modal__progress-track">
            <div className="jobs-modal__progress-fill" style={{ width: `${progressPct}%` }} />
          </div>
          <span className="jobs-modal__progress-count">{t('jobs.progress.count', { done, total })}</span>
        </div>
      )}

      {isRunning && (
        <div className="jobs-modal__meta">
          {runningElapsedSeconds !== null && (
            <span title={t('jobs.progress.elapsed', { time: formatElapsed(runningElapsedSeconds, units) })}>
              <Timer size={12} /> {formatElapsedCompact(runningElapsedSeconds, compactUnits)}
            </span>
          )}
          {etaSeconds !== null && (
            <span title={t('jobs.progress.eta', { time: formatElapsed(etaSeconds, units) })}>
              <Hourglass size={12} /> {formatElapsedCompact(etaSeconds, compactUnits)}
            </span>
          )}
        </div>
      )}

      {!isRunning && (finishedElapsedSeconds !== null || finishedAtLabel) && (
        <div className="jobs-modal__meta">
          {finishedElapsedSeconds !== null && (
            <span>{t('jobs.progress.took', { time: formatElapsed(finishedElapsedSeconds, units) })}</span>
          )}
          {finishedAtLabel && <span>{t('jobs.progress.finishedAt', { time: finishedAtLabel })}</span>}
        </div>
      )}
    </div>
  )
}
