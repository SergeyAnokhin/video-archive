import { Settings } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { TopBar } from './TopBar'
import { NavTools } from './NavTools'
import { SettingsModal, type TabId } from './SettingsModal'
import { JobsModal } from './JobsModal'
import { DuplicatesView } from './DuplicatesView'
import { DirectoryTree } from './DirectoryTree'
import { LibraryView } from './LibraryView'
import { BackendStatusPanel } from './BackendStatusPanel'
import { DEFAULT_LARGEST, type LargestMode } from '../utils/largestFiles'
import type { ActiveSearch } from '../utils/searchQuery'
import { isTypingTarget, matchesHotkey, modalCount } from '../utils/hotkeys'
import { useSource } from '../context/SourceContext'
import './AppLayout.css'

export function AppLayout() {
  const { t } = useTranslation()
  const { source, loading } = useSource()
  const [navOpen, setNavOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsTab, setSettingsTab] = useState<TabId>('source')
  const [jobsOpen, setJobsOpen] = useState(false)
  const [duplicatesOpen, setDuplicatesOpen] = useState(false)
  // The library grid lists the largest files instead of a folder; the chosen filters outlive closing it.
  const [largestOpen, setLargestOpen] = useState(false)
  const [largestMode, setLargestMode] = useState<LargestMode>(DEFAULT_LARGEST)
  const [selectedPath, setSelectedPath] = useState('')
  const [activeSearch, setActiveSearch] = useState<ActiveSearch | null>(null)
  // Bumped by "Home" so the library also drops what lives inside it (quick filter, selection).
  const [homeTick, setHomeTick] = useState(0)

  // "Home": leave every special mode (largest files, duplicates, search) and show the source root.
  function goHome() {
    setLargestOpen(false)
    setDuplicatesOpen(false)
    setActiveSearch(null)
    setSelectedPath('')
    setNavOpen(false)
    setHomeTick((tick) => tick + 1)
  }

  // App-wide shortcuts (see utils/hotkeys.ts). Settings/Jobs are modals
  // themselves, so their own shortcut still toggles them closed; any *other*
  // open dialog (player, info panel, ...) blocks all of these.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      const ownModals = (settingsOpen ? 1 : 0) + (jobsOpen ? 1 : 0)
      if (event.defaultPrevented || modalCount() > ownModals) {
        return
      }
      if (matchesHotkey(event, 'settings')) {
        event.preventDefault()
        setSettingsTab('source')
        setSettingsOpen((open) => !open)
      } else if (matchesHotkey(event, 'jobs')) {
        event.preventDefault()
        setJobsOpen((open) => !open)
      } else if (matchesHotkey(event, 'toggleTree') && !settingsOpen && !jobsOpen) {
        event.preventDefault()
        setNavOpen((open) => !open)
      } else if (matchesHotkey(event, 'rootFolder') && !settingsOpen && !jobsOpen && !isTypingTarget(event.target)) {
        event.preventDefault()
        goHome()
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [settingsOpen, jobsOpen])

  function handleSelectPath(path: string) {
    setLargestOpen(false)
    setSelectedPath(path)
    setNavOpen(false)
  }

  return (
    <div className="app-shell">
      <TopBar
        onMenuToggle={() => setNavOpen((open) => !open)}
        onHome={goHome}
        onSettingsToggle={() => {
          setSettingsTab('source')
          setSettingsOpen((open) => !open)
        }}
        onLeftoversClick={() => {
          setSettingsTab('backup')
          setSettingsOpen(true)
        }}
        onJobsToggle={() => setJobsOpen((open) => !open)}
        onDuplicatesToggle={() => setDuplicatesOpen((open) => !open)}
        onLargestFilesToggle={() => setLargestOpen((open) => !open)}
        activeSearch={activeSearch}
        onSearch={setActiveSearch}
        onClearSearch={() => setActiveSearch(null)}
        onOpenDirectory={handleSelectPath}
      />
      <div className="app-body">
        <nav
          className={`app-nav${navOpen ? ' app-nav--open' : ''}`}
          aria-label={t('sidebar.title')}
        >
          <NavTools
            onOpenDuplicates={() => {
              setNavOpen(false)
              setDuplicatesOpen(true)
            }}
            onOpenLargestFiles={() => {
              setNavOpen(false)
              setLargestOpen(true)
            }}
          />
          <h2 className="app-nav__title">{t('sidebar.title')}</h2>
          {source ? (
            <DirectoryTree selectedPath={selectedPath} onSelect={handleSelectPath} />
          ) : (
            <p className="app-nav__placeholder">{t('sidebar.noSource')}</p>
          )}
        </nav>

        {navOpen && (
          <button
            type="button"
            className="app-nav-backdrop"
            aria-label={t('topBar.menuToggle')}
            onClick={() => setNavOpen(false)}
          />
        )}

        <main className="app-main">
          {!loading && !source && (
            <div className="app-main__empty-state">
              <p>{t('library.noSource')}</p>
              <button type="button" onClick={() => setSettingsOpen(true)}>
                <Settings size={14} /> {t('topBar.settingsToggle')}
              </button>
              <BackendStatusPanel />
            </div>
          )}
          {source && (
            <LibraryView
              path={selectedPath}
              onNavigate={setSelectedPath}
              activeSearch={activeSearch}
              onSearch={setActiveSearch}
              onClearSearch={() => setActiveSearch(null)}
              largest={largestOpen ? largestMode : null}
              onLargestChange={setLargestMode}
              onCloseLargest={() => setLargestOpen(false)}
              homeTick={homeTick}
            />
          )}
        </main>
      </div>

      {settingsOpen && <SettingsModal key={settingsTab} initialTab={settingsTab} onClose={() => setSettingsOpen(false)} />}
      {jobsOpen && (
        <JobsModal onClose={() => setJobsOpen(false)} onNavigate={handleSelectPath} />
      )}
      {duplicatesOpen && source && <DuplicatesView path={selectedPath} onClose={() => setDuplicatesOpen(false)} onHome={goHome} />}
    </div>
  )
}
