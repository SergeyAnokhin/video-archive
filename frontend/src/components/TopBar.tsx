import { Copy, Eraser, Eye, EyeOff, ListChecks, Maximize2, Menu, Minimize2, Settings } from 'lucide-react'
import { useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { useMediaFit } from '../context/MediaFitContext'
import { usePreviewVisibility } from '../context/PreviewVisibilityContext'
import { useInterfaceSettings } from '../context/InterfaceSettingsContext'
import { useJobs } from '../context/JobsContext'
import { LibrarySearchBox } from './LibrarySearchBox'
import type { ActiveSearch } from '../utils/searchQuery'
import { THEME_PRESETS } from '../types/api'
import { THEME_ICON } from '../themeIcons'
import { BackendHealthWidget } from './BackendHealthWidget'
import { useTuneLeftovers } from '../hooks/useTuneLeftovers'
import { formatSize } from '../utils/format'
import { isTypingTarget, matchesHotkey, modalCount, withHotkey } from '../utils/hotkeys'
import './TopBar.css'

interface TopBarProps {
  onMenuToggle: () => void
  onSettingsToggle: () => void
  onLeftoversClick: () => void
  onJobsToggle: () => void
  onDuplicatesToggle: () => void
  activeSearch: ActiveSearch | null
  onSearch: (search: ActiveSearch) => void
  onClearSearch: () => void
  onOpenDirectory: (path: string) => void
}

export function TopBar({
  onMenuToggle,
  onSettingsToggle,
  onLeftoversClick,
  onJobsToggle,
  onDuplicatesToggle,
  activeSearch,
  onSearch,
  onClearSearch,
  onOpenDirectory,
}: TopBarProps) {
  const { t } = useTranslation()
  const { previewsVisible, toggle } = usePreviewVisibility()
  const { swapped: mediaFitSwapped, toggle: toggleMediaFit } = useMediaFit()
  const { theme, setTheme } = useInterfaceSettings()
  const { jobs, activeJob, activeJobItems } = useJobs()
  const nextTheme = THEME_PRESETS[(THEME_PRESETS.indexOf(theme) + 1) % THEME_PRESETS.length]
  const ThemeIcon = THEME_ICON[theme]
  const themeToggleLabel = t('topBar.switchTheme', { theme: t(`theme.${nextTheme}`) })

  const { leftovers } = useTuneLeftovers()
  const leftoversLabel = leftovers
    ? t('tunePreview.leftoversTooltip', { count: leftovers.count, size: formatSize(leftovers.total_bytes) })
    : ''

  const previewToggleLabel = t(
    previewsVisible ? 'topBar.hidePreviews' : 'topBar.showPreviews',
  )

  // Preview eye (H), theme cycle (L) and the leftovers eraser (Shift+E) have
  // keys too. Re-registered each render so the handlers are never stale.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || isTypingTarget(event.target) || modalCount() > 0) {
        return
      }
      if (matchesHotkey(event, 'togglePreviews')) {
        event.preventDefault()
        toggle()
      } else if (matchesHotkey(event, 'cycleTheme')) {
        event.preventDefault()
        setTheme(nextTheme)
      } else if (matchesHotkey(event, 'leftovers') && leftovers && leftovers.count > 0) {
        event.preventDefault()
        onLeftoversClick()
      } else if (matchesHotkey(event, 'duplicates')) {
        event.preventDefault()
        onDuplicatesToggle()
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  })

  const currentItem =
    [...activeJobItems].reverse().find((item) => item.status === 'running') ??
    [...activeJobItems].reverse().find((item) => item.status !== 'queued') ??
    null

  const activityLabel = activeJob
    ? t('jobs.indicatorTooltip', {
        jobType: t(`jobs.type.${activeJob.job_type}`, activeJob.job_type),
        current:
          currentItem?.item_key ??
          activeJob.scope_ref ??
          (activeJob.scope_type === 'files'
            ? t('jobs.scopeSelectedFiles', {
                count:
                  (Array.isArray(activeJob.parameters.file_ids) ? activeJob.parameters.file_ids.length : 0) +
                  (Array.isArray(activeJob.parameters.directory_paths) ? activeJob.parameters.directory_paths.length : 0),
              })
            : t('jobs.scopeWholeSource')),
      })
    : ''

  // Merged jobs-icon state (chat request): a running/queued job pulses the
  // icon with a slow glow, and any failed job (not just one interrupted by a
  // backend restart -- that finer distinction lives only on the job's own
  // row in JobsModal) rings it red, so a failure is noticeable without
  // opening the modal. Both can apply at once.
  const failedCount = jobs.filter((job) => job.status === 'failed').length
  const hasFailedJobs = failedCount > 0
  // Waiting jobs only: the running one is already shown by the glow, so the
  // badge counts what is still ahead in the queue.
  const queuedCount = jobs.filter((job) => job.status === 'queued').length
  const baseJobsLabel = hasFailedJobs
    ? t('jobs.failedBadge', { count: failedCount })
    : activeJob
      ? activityLabel
      : t('topBar.jobsToggle')
  const jobsToggleLabel =
    queuedCount > 0 ? `${baseJobsLabel} · ${t('jobs.queuedBadge', { count: queuedCount })}` : baseJobsLabel
  // Idle jobs button gets the fuller description; a running/failed/queued
  // state keeps its live status text, which is more useful than the blurb.
  const jobsTitle = withHotkey(
    !hasFailedJobs && !activeJob && queuedCount === 0 ? t('hint.jobs') : jobsToggleLabel,
    'jobs',
  )
  const jobsToggleClassName = [
    'top-bar__icon-btn',
    'top-bar__jobs-toggle',
    activeJob ? 'top-bar__jobs-toggle--running' : '',
    hasFailedJobs ? 'top-bar__jobs-toggle--failed' : '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <header className="top-bar">
      <button
        type="button"
        className="top-bar__icon-btn top-bar__menu-toggle"
        aria-label={t('topBar.menuToggle')}
        title={withHotkey(t('hint.menuToggle'), 'toggleTree')}
        onClick={onMenuToggle}
      >
        <Menu size={20} />
      </button>

      <span className="top-bar__title">{t('app.title')}</span>
      <BackendHealthWidget />

      <div className="top-bar__search-slot">
        <LibrarySearchBox
          activeSearch={activeSearch}
          onSearch={onSearch}
          onClear={onClearSearch}
          onOpenDirectory={onOpenDirectory}
        />
      </div>

      <div className="top-bar__actions">
        {leftovers && leftovers.count > 0 && (
          <button
            type="button"
            className="top-bar__icon-btn top-bar__leftovers"
            aria-label={leftoversLabel}
            title={withHotkey(leftoversLabel, 'leftovers')}
            onClick={onLeftoversClick}
          >
            <Eraser size={20} />
            <span className="top-bar__jobs-toggle-badge" aria-hidden="true">
              {leftovers.count > 9 ? '9+' : leftovers.count}
            </span>
          </button>
        )}

        <button
          type="button"
          className="top-bar__icon-btn"
          aria-label={t('topBar.duplicates')}
          title={withHotkey(t('hint.duplicates'), 'duplicates')}
          onClick={onDuplicatesToggle}
        >
          <Copy size={20} />
        </button>

        <button
          type="button"
          className={jobsToggleClassName}
          aria-label={jobsToggleLabel}
          title={jobsTitle}
          onClick={onJobsToggle}
        >
          <ListChecks size={20} />
          {hasFailedJobs && (
            <span className="top-bar__jobs-toggle-badge" aria-hidden="true">
              {failedCount > 9 ? '9+' : failedCount}
            </span>
          )}
          {queuedCount > 0 && (
            <span
              className="top-bar__jobs-toggle-badge top-bar__jobs-toggle-badge--queued"
              aria-hidden="true"
            >
              {queuedCount > 9 ? '9+' : queuedCount}
            </span>
          )}
        </button>

        <button
          type="button"
          className="top-bar__icon-btn"
          aria-pressed={mediaFitSwapped}
          aria-label={t('hint.mediaFitLabel')}
          title={withHotkey(t('hint.mediaFit'), 'mediaFit')}
          onClick={toggleMediaFit}
        >
          {mediaFitSwapped ? <Minimize2 size={20} /> : <Maximize2 size={20} />}
        </button>

        <button
          type="button"
          className="top-bar__icon-btn"
          aria-pressed={previewsVisible}
          aria-label={previewToggleLabel}
          title={withHotkey(previewsVisible ? t('hint.hidePreviews') : t('hint.showPreviews'), 'togglePreviews')}
          onClick={toggle}
        >
          {previewsVisible ? <Eye size={20} /> : <EyeOff size={20} />}
        </button>

        <button
          type="button"
          className="top-bar__icon-btn"
          aria-label={themeToggleLabel}
          title={withHotkey(themeToggleLabel, 'cycleTheme')}
          onClick={() => setTheme(nextTheme)}
        >
          <ThemeIcon size={20} />
        </button>

        <button
          type="button"
          className="top-bar__icon-btn"
          aria-label={t('topBar.settingsToggle')}
          title={withHotkey(t('hint.settings'), 'settings')}
          onClick={onSettingsToggle}
        >
          <Settings size={20} />
        </button>
      </div>
    </header>
  )
}
