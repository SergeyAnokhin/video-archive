import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  ArrowDownAZ,
  CalendarDays,
  FileSearch2,
  Stamp,
  FolderPlus,
  HardDrive,
  History,
  Home,
  Images,
  MoreVertical,
  RefreshCcw,
  RefreshCw,
  ScrollText,
  Search,
  Tag,
  Tags,
  Trash2,
  Wand2,
  X,
} from 'lucide-react'
import { useJobs } from '../context/JobsContext'
import { useLibrarySelection } from '../hooks/useLibrarySelection'
import { BreadcrumbSwitcher } from './BreadcrumbSwitcher'
import { ConvertDirectoryDialog } from './ConvertDirectoryDialog'
import { CreateFolderDialog } from './CreateFolderDialog'
import { FileConvertModal } from './FileConvertModal'
import { FileInfoPanel } from './FileInfoPanel'
import { FileTuneModal } from './FileTuneModal'
import { ImageTuneModal } from './ImageTuneModal'
import { GenerateScriptDialog } from './GenerateScriptDialog'
import { HistoryFolderMenu } from './HistoryFolderMenu'
import { ImageViewerModal } from './ImageViewerModal'
import { FileCard, FolderCard } from './LibraryCards'
import { BulkTagDialog } from './BulkTagDialog'
import { MoveFilesDialog } from './MoveFilesDialog'
import { SelectionBar } from './SelectionBar'
import { MoveFileDialog } from './MoveFileDialog'
import { OrphanedPreviewsDialog } from './OrphanedPreviewsDialog'
import { SplitByDateDialog } from './SplitByDateDialog'
import { TrashDialog } from './TrashDialog'
import { PlaybackModal } from './PlaybackModal'
import { PreviewDirectoryDialog } from './PreviewDirectoryDialog'
import { LargestToolbar } from './LargestToolbar'
import { SearchResults } from './SearchResults'
import { SimilarFilesModal } from './SimilarFilesModal'
import { TagDirectoryDialog } from './TagDirectoryDialog'
import { TagBenchmarkModal } from './TagBenchmarkModal'
import { TagLabModal } from './TagLabModal'
import { api, ApiError, tryApi } from '../api/client'
import type { DirectoryChildrenResponse, DirectoryRefreshResponse, FileEntry, JobSummary } from '../types/api'
import { formatSize } from '../utils/format'
import { useLargestFiles } from '../hooks/useLargestFiles'
import { filesBeingConverted, type ConvertState, type LargestMode } from '../utils/largestFiles'
import { hasEscapeHandlers } from '../hooks/useEscapeClose'
import { isTypingTarget, matchesHotkey, modalCount, withHotkey } from '../utils/hotkeys'
import { refreshPreviewCache } from '../utils/previewUrl'
import { keepInViewport } from '../utils/keepInViewport'
import { getRecentFolderVisits, recordFolderVisit, recordRecentFolder } from '../utils/recentFolders'
import { recordRecentlyViewed } from '../utils/recentlyViewed'
import { cursorMoveForCode, type NavItem } from '../utils/selection'
import type { ActiveSearch } from '../utils/searchQuery'
import { SORT_OPTIONS, sortDirectories, sortFiles, type SortBy } from '../utils/sortFiles'
import './LibraryView.css'

interface LibraryViewProps {
  path: string
  onNavigate: (path: string) => void
  activeSearch: ActiveSearch | null
  onSearch: (search: ActiveSearch) => void
  onClearSearch: () => void
  /** Set while the grid lists the largest files of the source instead of a folder. */
  largest?: LargestMode | null
  onLargestChange?: (mode: LargestMode) => void
  onCloseLargest?: () => void
  /** Bumped by the top bar's Home: drop the quick filter and the selection even when already at the root. */
  homeTick?: number
}

// Mirrors the top-bar theme cycle button (TopBar.tsx): a single icon button
// that steps through a small fixed set of options on click, rather than a
// dropdown -- avoids sitting a dropdown right next to the job-creating icon
// buttons (convert/preview/tag).
// "Split by date" appears in the folder menu once a folder holds more files than this.
const DATE_SPLIT_MIN_FILES = 100

const NO_CONVERTING: ReadonlyMap<string, ConvertState> = new Map()

const SORT_ICON: Record<SortBy, typeof ArrowDownAZ> = {
  name: ArrowDownAZ,
  size: HardDrive,
  tags: Tag,
}

const SORT_LABEL_KEY: Record<SortBy, string> = {
  name: 'library.sortByName',
  size: 'library.sortBySize',
  tags: 'library.sortByTags',
}

export function LibraryView({
  path,
  onNavigate,
  activeSearch,
  onSearch,
  onClearSearch,
  largest = null,
  onLargestChange,
  onCloseLargest,
  homeTick = 0,
}: LibraryViewProps) {
  const { t } = useTranslation()
  const { jobs, activeJob, jobItemsById, refresh: refreshJobs } = useJobs()
  const converting = largest ? filesBeingConverted(jobs, jobItemsById) : null
  const [data, setData] = useState<DirectoryChildrenResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [errorCode, setErrorCode] = useState<string | undefined>(undefined)
  const [rescanning, setRescanning] = useState(false)
  const [convertDirOpen, setConvertDirOpen] = useState(false)
  const [convertFile, setConvertFile] = useState<FileEntry | null>(null)
  const [tuneFile, setTuneFile] = useState<FileEntry | null>(null)
  const [previewDirOpen, setPreviewDirOpen] = useState(false)
  const [previewingFileId, setPreviewingFileId] = useState<string | null>(null)
  const [tagDirOpen, setTagDirOpen] = useState(false)
  const [tagLabFile, setTagLabFile] = useState<FileEntry | null>(null)
  const [tagTuneFile, setTagTuneFile] = useState<FileEntry | null>(null)
  const [playingFile, setPlayingFile] = useState<FileEntry | null>(null)
  const [similarFile, setSimilarFile] = useState<FileEntry | null>(null)
  const [infoFile, setInfoFile] = useState<FileEntry | null>(null)
  const [moveFile, setMoveFile] = useState<FileEntry | null>(null)
  const [overflowOpen, setOverflowOpen] = useState(false)
  const [generateScriptOpen, setGenerateScriptOpen] = useState(false)
  const [orphanedPreviewsOpen, setOrphanedPreviewsOpen] = useState(false)
  const [trashOpen, setTrashOpen] = useState(false)
  const [splitByDateOpen, setSplitByDateOpen] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [sortBy, setSortBy] = useState<SortBy>('name')
  const [reloadTick, setReloadTick] = useState(0)
  // Largest-files mode: the grid's data comes from this list instead of a folder.
  const { list: largestList, failed: largestFailed } = useLargestFiles(largest, reloadTick, converting ?? NO_CONVERTING)
  useEffect(() => {
    if (largest) {
      setData(largestList ? { path: '', directories: [], files: largestList.files } : null)
      setError(largestFailed && !largestList ? t('largest.loadFailed') : null)
      setErrorCode(undefined)
    }
  }, [largest, largestList, largestFailed, t])
  const [searchFiles, setSearchFiles] = useState<FileEntry[]>([])
  const [createFolderOpen, setCreateFolderOpen] = useState(false)
  const [quickFilterOpen, setQuickFilterOpen] = useState(false)
  const [quickFilterText, setQuickFilterText] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [bulkTagsOpen, setBulkTagsOpen] = useState(false)
  const [bulkMoveOpen, setBulkMoveOpen] = useState(false)
  const [bulkConvertOpen, setBulkConvertOpen] = useState(false)
  const [bulkAiTagOpen, setBulkAiTagOpen] = useState(false)
  const [bulkBusy, setBulkBusy] = useState(false)
  const [bulkStatus, setBulkStatus] = useState<{ text: string; error?: boolean } | null>(null)
  const gridRef = useRef<HTMLDivElement | null>(null)
  // Background check of the opened folder against the source (see the effect below).
  const [checking, setChecking] = useState(false)
  const [folderCheck, setFolderCheck] = useState<DirectoryRefreshResponse | null>(null)
  const overflowRef = useRef<HTMLDivElement | null>(null)
  const historyRef = useRef<HTMLDivElement | null>(null)
  const quickFilterRef = useRef<HTMLDivElement | null>(null)
  const toolbarRef = useRef<HTMLDivElement | null>(null)
  const breadcrumbNavRef = useRef<HTMLElement | null>(null)
  const toolbarActionsRef = useRef<HTMLDivElement | null>(null)
  const [toolbarWrapped, setToolbarWrapped] = useState(false)
  const prevActiveJobRef = useRef<JobSummary | null>(null)
  // FileInfoPanel reports each successful tag mutation here; the pending
  // flag turns into one refetch when the panel closes.
  const infoTagsChangedRef = useRef(false)
  // Same batching for tags added via the playback screen's quick tag-add
  // control -- see closePlayback()/openInfoFromPlayback().
  const playingTagsChangedRef = useRef(false)
  // Per-file job items already completed and folded into this directory's
  // data, so a still-running job's later poll ticks don't re-trigger the
  // same reload.
  const appliedCompletedItemIdsRef = useRef<Set<string>>(new Set())
  // Tracks which folder path the grid was last loaded for, so a same-folder
  // silent reload can be told apart from an actual navigation (see the data
  // effect below).
  const lastLoadedPathRef = useRef<string | null>(null)

  // A finished job (preview/tag/convert) may have changed this directory's
  // files, but nothing else refetches on job completion -- do it here so a
  // newly generated thumbnail/status shows up without a manual reload.
  useEffect(() => {
    if (prevActiveJobRef.current && !activeJob) {
      setReloadTick((tick) => tick + 1)
    }
    prevActiveJobRef.current = activeJob
  }, [activeJob])

  // Live per-item updates: as soon as an individual file's job item finishes
  // (rather than waiting for the whole job to finish), reload this directory
  // so its new preview/tags/conversion result shows up immediately.
  useEffect(() => {
    if (activeSearch || !data) {
      return
    }
    const currentFileIds = new Set(data.files.map((file) => file.id))
    const newlyCompleted = Object.values(jobItemsById)
      .flat()
      .filter(
        (item) =>
          item.status === 'completed' &&
          item.file_id &&
          currentFileIds.has(item.file_id) &&
          !appliedCompletedItemIdsRef.current.has(item.id),
      )
    if (newlyCompleted.length === 0) {
      return
    }
    for (const item of newlyCompleted) {
      appliedCompletedItemIdsRef.current.add(item.id)
    }
    setReloadTick((tick) => tick + 1)
  }, [jobItemsById, data, activeSearch])

  // The info panel holds a snapshot of the file it was opened with; swap in
  // the reloaded listing's copy so a regenerated collage (new
  // `preview_generated_at`) shows up without reopening the panel.
  useEffect(() => {
    const files = activeSearch ? searchFiles : data?.files
    if (!files) {
      return
    }
    setInfoFile((current) => (current ? (files.find((file) => file.id === current.id) ?? current) : current))
  }, [activeSearch, searchFiles, data])

  useEffect(() => {
    if (!overflowOpen) {
      return
    }
    function handleClickOutside(event: MouseEvent) {
      if (overflowRef.current && !overflowRef.current.contains(event.target as Node)) {
        setOverflowOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [overflowOpen])

  useEffect(() => {
    if (!historyOpen) {
      return
    }
    function handleClickOutside(event: MouseEvent) {
      if (historyRef.current && !historyRef.current.contains(event.target as Node)) {
        setHistoryOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [historyOpen])

  useEffect(() => {
    if (!quickFilterOpen) {
      return
    }
    function handleClickOutside(event: MouseEvent) {
      if (quickFilterRef.current && !quickFilterRef.current.contains(event.target as Node)) {
        setQuickFilterOpen(false)
        setQuickFilterText('')
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [quickFilterOpen])

  // Quick filter is scoped to whatever listing is on screen -- reset it on
  // folder navigation and when a global search takes over, so a stale filter
  // can't silently hide everything in the new context.
  useEffect(() => {
    setQuickFilterOpen(false)
    setQuickFilterText('')
  }, [path, activeSearch, homeTick])

  useEffect(() => {
    if (activeSearch) {
      return
    }
    let cancelled = false
    // Only show the loading state when actually navigating to a different
    // folder -- a same-folder reload (job completion, move/delete, live
    // per-item update) fetches quietly and swaps the grid's data in place,
    // so cards update without a flash back to "Loading...". The largest-files
    // list is one location whatever its filters, so changing them swaps in place too.
    if (largest) {
      lastLoadedPathRef.current = '\0largest' // the list comes from `useLargestFiles`
      return
    }
    const isNewLocation = lastLoadedPathRef.current !== path
    lastLoadedPathRef.current = path
    if (isNewLocation) {
      setData(null)
      setError(null)
      setErrorCode(undefined)
    }

    async function load() {
      try {
        const params = new URLSearchParams({ path, include_status: 'true', include_top_tags: 'true' })
        const json = await api<DirectoryChildrenResponse>(`/api/directories/children?${params.toString()}`)
        if (!cancelled) {
          setData(json)
          setError(null)
          setErrorCode(undefined)
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err))
          setErrorCode(err instanceof ApiError ? err.code : undefined)
        }
      } finally {
        if (!cancelled) {
          setRefreshing(false)
        }
      }
    }

    void load()
    return () => {
      cancelled = true
    }
  }, [path, activeSearch, reloadTick, !!largest])

  // Quick single-folder sync against the source each time a folder is opened:
  // the grid above shows the cached listing instantly, this re-lists just this
  // folder (one round trip) and reloads the grid only if something differs --
  // so a folder changed from another machine is current without a full rescan.
  // Failures (source busy/unreachable) are silent; the cached listing stays.
  useEffect(() => {
    if (activeSearch || largest) {
      return
    }
    let cancelled = false
    setFolderCheck(null)
    setChecking(true)
    void tryApi<DirectoryRefreshResponse>(`/api/directories/refresh?path=${encodeURIComponent(path)}`, {
      method: 'POST',
    }).then((result) => {
      if (cancelled) {
        return
      }
      setChecking(false)
      if (result && result.status !== 'skipped') {
        setFolderCheck(result)
        if (result.status === 'updated') {
          setReloadTick((tick) => tick + 1)
        }
      }
    })
    return () => {
      cancelled = true
    }
  }, [path, activeSearch, !!largest])

  const segments = path ? path.split('/') : []
  const recentVisits = getRecentFolderVisits().filter((visitPath) => visitPath !== path)

  // The toolbar's action icons collapse via width media queries (see
  // LibraryView.css), but a long breadcrumb can push the whole action
  // cluster onto its own line well before either breakpoint is crossed --
  // once that happens there's a full row of free width and no reason to
  // keep them hidden behind "⋮". Detect the wrap by comparing
  // the two flex children's offsetTop instead of tracking width in JS.
  useEffect(() => {
    const toolbar = toolbarRef.current
    if (!toolbar) return
    const WRAPPED_CLASS = 'library-view__toolbar-actions--wrapped'
    function checkWrap() {
      const nav = breadcrumbNavRef.current
      const actions = toolbarActionsRef.current
      if (!nav || !actions) return
      // Measuring the actions cluster while it's already expanded (wrapped
      // class applied) is self-reinforcing: the expanded icon row is wider,
      // so it "doesn't fit" next to nav even once nav has shrunk back down
      // (e.g. after navigating back to root) -- the wrapped state could
      // never clear itself. Force the collapsed sizing back on first, then
      // measure against *that*, which answers the real question ("does the
      // normally-collapsed toolbar need to wrap") instead of the circular
      // one.
      const wasWrapped = actions.classList.contains(WRAPPED_CLASS)
      if (wasWrapped) actions.classList.remove(WRAPPED_CLASS)
      // `nav` has its own internal flex-wrap (search/refresh can drop to a
      // second sub-line on their own), which makes nav taller without the
      // actions cluster having moved to a new *toolbar* line at all --
      // comparing raw offsetTop falsely read that as "wrapped" (with
      // align-items: center, a taller nav vertically centers the shorter
      // actions block below nav's own top). Only count it as wrapped once
      // actions starts at or below nav's bottom edge, i.e. no vertical
      // overlap between the two -- that's the only case where actions
      // truly landed on the toolbar's own next flex line.
      const isWrapped = actions.offsetTop >= nav.offsetTop + nav.offsetHeight
      if (isWrapped) actions.classList.add(WRAPPED_CLASS)
      setToolbarWrapped(isWrapped)
    }
    checkWrap()
    const observer = new ResizeObserver(checkWrap)
    observer.observe(toolbar)
    // Belt-and-suspenders alongside the observer above: a plain window
    // resize (no navigation, so `path` doesn't change and this effect
    // doesn't re-run) must still be able to trigger a recheck.
    window.addEventListener('resize', checkWrap)
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', checkWrap)
    }
  }, [path])

  // A brand-new (or just-switched-to) source's directories/files rows only
  // exist once its background `rescan` job finishes -- until then, even the
  // root path 404s ("directory_not_found"), which is expected here, not a
  // real error, not a failure to surface. `reloadTick`'s
  // job-completion effect above retries automatically once the job ends.
  const sourceScanInProgress = activeJob?.job_type === 'rescan' && activeJob.scope_type === 'source'
  const showScanningState = error && errorCode === 'directory_not_found' && sourceScanInProgress

  // Next/prev navigation in PlaybackModal/ImageViewerModal/FileInfoPanel
  // walks this directory's own sorted listing while browsing, or the search
  // results' own on-screen order (`searchFiles`, kept in sync by
  // SearchResults' `onFilesChanged`) while a search is active.
  // The largest-files list arrives already in size order and keeps it.
  const sortedFiles = activeSearch ? searchFiles : data ? (largest ? data.files : sortFiles(data.files, sortBy)) : []
  const sortedDirectories = data ? sortDirectories(data.directories, sortBy) : []

  // Quick filter (magnifying-glass button next to the breadcrumb) narrows the
  // on-screen grid client-side by substring match, for both folders and
  // files. It only ever applies to the normal browsing grid --
  // the search branch's own list passes through unchanged so activeSearch's
  // existing behavior is untouched.
  const quickFilterQuery = quickFilterText.trim().toLowerCase()

  const visibleDirectories =
    !activeSearch && !largest && quickFilterQuery
      ? sortedDirectories.filter((dir) => dir.name.toLowerCase().includes(quickFilterQuery))
      : sortedDirectories

  const visibleFiles =
    !activeSearch && !largest && quickFilterQuery
      ? sortedFiles.filter((file) => file.file_name.toLowerCase().includes(quickFilterQuery))
      : sortedFiles

  // Keyboard cursor + multi-select over the browsing grid (folders first,
  // then files, the order they are drawn in). Not offered inside a search.
  const navItems: NavItem[] = activeSearch
    ? []
    : [
        ...visibleDirectories.map((dir) => ({ key: `dir:${dir.path}`, kind: 'dir' as const, id: dir.path })),
        ...visibleFiles.map((file) => ({ key: `file:${file.id}`, kind: 'file' as const, id: file.id })),
      ]
  const selection = useLibrarySelection(navItems)
  const selectedFiles = visibleFiles.filter((file) => selection.selected.has(file.id))
  const hasSelection = selection.selectedFileIds.length + selection.selectedDirPaths.length > 0
  const canBulkConvert = selection.selectedDirPaths.length > 0 || selectedFiles.some((file) => file.is_video_supported)
  const clearSelection = selection.clear
  useEffect(() => {
    if (homeTick) clearSelection()
  }, [homeTick, clearSelection])

  const playingIndex = playingFile ? visibleFiles.findIndex((f) => f.id === playingFile.id) : -1
  const infoIndex = infoFile ? visibleFiles.findIndex((f) => f.id === infoFile.id) : -1
  const tagLabIndex = tagLabFile ? visibleFiles.findIndex((f) => f.id === tagLabFile.id) : -1

  // Moving or deleting a file from the full-screen player/viewer keeps the
  // viewer open on the next file (the previous one when it was the last), so a
  // folder can be sorted through one file after another; it closes only when
  // none is left. "Next" is the neighbour in `visibleFiles`, i.e. in the sort
  // order (and quick filter) the grid is showing.
  function advanceViewerAfterRemoval() {
    const target =
      playingIndex >= 0 ? (visibleFiles[playingIndex + 1] ?? visibleFiles[playingIndex - 1] ?? null) : null
    if (target?.is_video_supported) {
      recordRecentlyViewed(target.id)
    }
    setPlayingFile(target)
    setReloadTick((tick) => tick + 1)
  }

  function handleMovedFromViewer() {
    advanceViewerAfterRemoval()
  }

  async function handleDeleteFromViewer(fileId: string) {
    const deleted = await tryApi(`/api/files/${fileId}`, { method: 'DELETE' })
    if (deleted !== null) {
      advanceViewerAfterRemoval()
    }
  }

  function handleMoved() {
    setPlayingFile(null)
    setInfoFile(null)
    setReloadTick((tick) => tick + 1)
  }

  function goToPlayingOffset(offset: number) {
    const target = visibleFiles[playingIndex + offset]
    if (target) {
      if (target.is_video_supported) {
        recordRecentlyViewed(target.id)
      }
      setPlayingFile(target)
    }
  }

  function goToInfoOffset(offset: number) {
    const target = visibleFiles[infoIndex + offset]
    if (target) {
      setInfoFile(target)
    }
  }

  function goToTagLabOffset(offset: number) {
    const target = visibleFiles[tagLabIndex + offset]
    if (target) {
      setTagLabFile(target)
    }
  }

  function handleQuickFilterToggle() {
    setQuickFilterOpen((open) => !open)
    if (quickFilterOpen) {
      setQuickFilterText('')
    }
  }

  function handleManualRefresh() {
    setRefreshing(true)
    // Also re-fetch this folder's preview images, bypassing the browser cache.
    refreshPreviewCache({
      fileIds: data?.files.map((file) => file.id),
      folderPaths: data?.directories.map((dir) => dir.path),
    })
    setReloadTick((tick) => tick + 1)
  }

  function closePlayback() {
    setPlayingFile(null)
    if (playingTagsChangedRef.current) {
      playingTagsChangedRef.current = false
      setReloadTick((tick) => tick + 1)
    }
  }

  // Playback screen's quick tag-add button switches straight
  // into the info panel for the same file instead of stacking a second
  // overlay -- any tag added while still on the playback screen carries
  // forward into the info panel's own batched refresh-on-close.
  function openInfoFromPlayback() {
    if (playingTagsChangedRef.current) {
      playingTagsChangedRef.current = false
      infoTagsChangedRef.current = true
    }
    setInfoFile(playingFile)
    setPlayingFile(null)
  }

  function closeInfoPanel() {
    setInfoFile(null)
    if (infoTagsChangedRef.current) {
      infoTagsChangedRef.current = false
      setReloadTick((tick) => tick + 1)
    }
  }

  // Info panel's collage/thumbnail click -- the reverse of
  // openInfoFromPlayback: switch straight into the fullscreen playback/image
  // screen for the same file instead of stacking a second overlay.
  function openPlaybackFromInfo() {
    if (infoTagsChangedRef.current) {
      infoTagsChangedRef.current = false
      playingTagsChangedRef.current = true
    }
    if (infoFile?.is_video_supported) {
      recordRecentlyViewed(infoFile.id)
    }
    setPlayingFile(infoFile)
    setInfoFile(null)
  }

  const nextSortBy = SORT_OPTIONS[(SORT_OPTIONS.indexOf(sortBy) + 1) % SORT_OPTIONS.length]
  const SortIcon = SORT_ICON[sortBy]
  const sortToggleLabel = t('library.sortToggle', { mode: t(SORT_LABEL_KEY[nextSortBy]) })

  const directoryActions = [
    {
      key: 'convert',
      label: t('library.convert'),
      hint: t('hint.convertFolder'),
      hotkey: 'convertFolder' as const,
      icon: <Wand2 size={16} />,
      onClick: () => setConvertDirOpen(true),
    },
    {
      key: 'preview',
      label: t('library.preview'),
      hint: t('hint.previewFolder'),
      hotkey: 'previewFolder' as const,
      icon: <Images size={16} />,
      onClick: () => setPreviewDirOpen(true),
    },
    {
      key: 'tag',
      label: t('library.tag'),
      hint: t('hint.tagFolder'),
      hotkey: 'tagFolder' as const,
      icon: <Tags size={16} />,
      onClick: () => setTagDirOpen(true),
    },
  ]

  async function handleEmptyTrash() {
    if (!window.confirm(t('trash.confirmEmpty'))) {
      return
    }
    await tryApi('/api/trash', { method: 'DELETE' })
  }

  async function handleRescan() {
    setRescanning(true)
    try {
      await tryApi('/api/jobs/rescan-directory', {
        method: 'POST',
        body: { path },
      })
      await refreshJobs()
    } finally {
      setRescanning(false)
    }
  }

  async function handleRescanWithMediaInfo() {
    setRescanning(true)
    try {
      await tryApi('/api/jobs/rescan-directory', {
        method: 'POST',
        body: { path, with_media_info: true },
      })
      await refreshJobs()
    } finally {
      setRescanning(false)
    }
  }

  async function handleEmbedMetadata() {
    if (!window.confirm(t('library.embedMetadataConfirm', { path: path || t('library.root') }))) {
      return
    }
    await tryApi('/api/jobs/embed-metadata', { method: 'POST', body: { path } })
    await refreshJobs()
  }

  const moreMenuActions = [
    { key: 'rescan', label: t('library.rescan'), icon: <RefreshCw size={16} />, onClick: handleRescan },
    {
      key: 'rescanWithMediaInfo',
      label: t('library.rescanWithMediaInfo'),
      icon: <FileSearch2 size={16} />,
      onClick: handleRescanWithMediaInfo,
    },
    {
      key: 'embedMetadata',
      label: t('library.embedMetadata'),
      icon: <Stamp size={16} />,
      onClick: () => void handleEmbedMetadata(),
    },
    {
      key: 'generateScript',
      label: t('library.generateScript'),
      icon: <ScrollText size={16} />,
      onClick: () => setGenerateScriptOpen(true),
    },
    // Offered only for a crowded folder: below this a split just adds
    // folders to click through.
    ...(!activeSearch && (data?.files.length ?? 0) > DATE_SPLIT_MIN_FILES
      ? [
          {
            key: 'splitByDate',
            label: t('library.splitByDate'),
            icon: <CalendarDays size={16} />,
            onClick: () => setSplitByDateOpen(true),
          },
        ]
      : []),
    {
      key: 'deleteOrphanedPreviews',
      label: t('library.deleteOrphanedPreviews'),
      icon: <Trash2 size={16} />,
      onClick: () => setOrphanedPreviewsOpen(true),
    },
    {
      key: 'openTrash',
      label: t('library.openTrash'),
      icon: <Trash2 size={16} />,
      onClick: () => setTrashOpen(true),
    },
    {
      key: 'emptyTrash',
      label: t('library.emptyTrash'),
      icon: <Trash2 size={16} />,
      onClick: () => void handleEmptyTrash(),
    },
  ]

  const overflowActions = [...directoryActions, ...moreMenuActions]

  async function handlePreviewFile(fileId: string) {
    setPreviewingFileId(fileId)
    try {
      await tryApi('/api/jobs/preview-file', {
        method: 'POST',
        body: { file_id: fileId },
      })
      await refreshJobs()
    } finally {
      setPreviewingFileId(null)
    }
  }

  async function handleDeleteFile(fileId: string) {
    const deleted = await tryApi(`/api/files/${fileId}`, { method: 'DELETE' })
    if (deleted !== null) {
      setInfoFile(null)
      setPlayingFile(null)
      setReloadTick((tick) => tick + 1)
    }
  }

  async function handleDeleteSelected() {
    const ids = selection.selectedFileIds
    const dirs = selection.selectedDirPaths
    const total = ids.length + dirs.length
    if (total === 0 || bulkBusy) {
      return
    }
    setBulkBusy(true)
    let deleted = 0
    let failed = 0
    const targets = [
      ...ids.map((id) => `/api/files/${id}`),
      ...dirs.map((dirPath) => `/api/directories?${new URLSearchParams({ path: dirPath }).toString()}`),
    ]
    for (const [index, url] of targets.entries()) {
      setBulkStatus({ text: t('selection.deleting', { done: index, total }) })
      if ((await tryApi(url, { method: 'DELETE' })) !== null) {
        deleted += 1
      } else {
        failed += 1
      }
    }
    setBulkStatus(failed > 0 ? { text: t('selection.deletedPartly', { deleted, failed }), error: true } : null)
    setBulkBusy(false)
    setReloadTick((tick) => tick + 1)
  }

  function openPlay(file: FileEntry) {
    if (file.is_video_supported) {
      recordRecentlyViewed(file.id)
    }
    if (!largest) {
      recordRecentFolder(path)
      recordFolderVisit(path)
    }
    selection.setCursor(`file:${file.id}`)
    setPlayingFile(file)
  }

  async function handleToggleFavoriteFolder(dirPath: string, favorite: boolean) {
    const saved = await tryApi('/api/directories/favorite', {
      method: 'PUT',
      body: { path: dirPath, favorite },
    })
    if (saved !== null) {
      setReloadTick((tick) => tick + 1)
    }
  }

  async function handleDeleteFolder(dirPath: string) {
    try {
      await api(`/api/directories?${new URLSearchParams({ path: dirPath }).toString()}`, {
        method: 'DELETE',
      })
      setReloadTick((tick) => tick + 1)
    } catch (err) {
      const code = err instanceof ApiError ? err.code : undefined
      window.alert(code === 'directory_not_empty' ? t('library.deleteFolderNotEmpty') : t('library.deleteFolderFailed'))
    }
  }

  // Folder-level shortcuts (Total Commander style, see utils/hotkeys.ts). They
  // stay quiet while typing in a field and while any dialog -- the player, the
  // info panel, a convert dialog -- is open on top of the library.
  // Re-registered on every render so the handlers are never stale.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || isTypingTarget(event.target) || modalCount() > 0) {
        return
      }
      if (largest) {
        // No folder here: only reload, and Esc (with nothing else to close or
        // clear first) goes back to the folder view.
        if (matchesHotkey(event, 'refresh')) {
          event.preventDefault()
          setReloadTick((tick) => tick + 1)
        } else if (matchesHotkey(event, 'close') && !hasSelection && !hasEscapeHandlers()) {
          event.preventDefault()
          onCloseLargest?.()
        }
        return
      }
      if (matchesHotkey(event, 'createFolder')) {
        event.preventDefault()
        setCreateFolderOpen(true)
      } else if (matchesHotkey(event, 'parentFolder') && !activeSearch && segments.length > 0) {
        event.preventDefault()
        onNavigate(segments.slice(0, -1).join('/'))
      } else if (matchesHotkey(event, 'refresh') && !activeSearch) {
        event.preventDefault()
        handleManualRefresh()
      } else if (matchesHotkey(event, 'quickFilter') && !activeSearch) {
        event.preventDefault()
        handleQuickFilterToggle()
      } else if (matchesHotkey(event, 'folderHistory') && recentVisits.length > 0) {
        event.preventDefault()
        setHistoryOpen(true)
      } else if (matchesHotkey(event, 'rootFolder') && path) {
        event.preventDefault()
        onNavigate('')
      } else if (matchesHotkey(event, 'sort')) {
        event.preventDefault()
        setSortBy(nextSortBy)
      } else if (matchesHotkey(event, 'convertFolder')) {
        event.preventDefault()
        setConvertDirOpen(true)
      } else if (matchesHotkey(event, 'previewFolder')) {
        event.preventDefault()
        setPreviewDirOpen(true)
      } else if (matchesHotkey(event, 'tagFolder')) {
        event.preventDefault()
        setTagDirOpen(true)
      } else if (matchesHotkey(event, 'moreActions')) {
        event.preventDefault()
        setOverflowOpen((open) => !open)
      } else if (matchesHotkey(event, 'close') && activeSearch) {
        onClearSearch()
      } else if (
        matchesHotkey(event, 'close') &&
        segments.length > 0 &&
        !hasSelection &&
        !overflowOpen &&
        !historyOpen &&
        !hasEscapeHandlers()
      ) {
        // Esc closes an open menu or clears a selection first (those handle it
        // themselves); with nothing of that open it goes up a level, like
        // Backspace.
        event.preventDefault()
        onNavigate(segments.slice(0, -1).join('/'))
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  })

  // Move the real focus with the cursor, so Enter opens the card under it
  // natively and the card scrolls into view.
  useEffect(() => {
    if (!selection.cursorKey || !gridRef.current) {
      return
    }
    const card = [...gridRef.current.querySelectorAll<HTMLElement>('[data-nav-key]')].find(
      (element) => element.dataset.navKey === selection.cursorKey,
    )
    const focusable = card?.classList.contains('library-card--folder')
      ? card
      : card?.querySelector<HTMLElement>('.library-card__thumb')
    focusable?.focus({ preventScroll: true })
    card?.scrollIntoView({ block: 'nearest' })
  }, [selection.cursorKey])

  // Total Commander-style grid keys: arrows/Home/End move the cursor
  // (Shift extends the selection), Space toggles the file under it, Ctrl+A
  // selects every file, Del deletes the selection (or the file under the
  // cursor), F6 moves, T tags, Esc clears. Capture phase so Space and the
  // arrows win over a focused card's own key handling.
  useEffect(() => {
    function inGrid(target: EventTarget | null) {
      return target === document.body || (target instanceof Node && !!gridRef.current?.contains(target))
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (
        activeSearch ||
        bulkBusy ||
        event.defaultPrevented ||
        isTypingTarget(event.target) ||
        modalCount() > 0 ||
        overflowOpen ||
        historyOpen
      ) {
        return
      }
      const move = cursorMoveForCode(event.code)
      if (move && !event.ctrlKey && !event.altKey && !event.metaKey) {
        if (navItems.length > 0) {
          event.preventDefault()
          const columns = gridRef.current
            ? getComputedStyle(gridRef.current).gridTemplateColumns.split(' ').filter(Boolean).length
            : 1
          selection.moveCursor(move, columns, event.shiftKey)
        }
      } else if (matchesHotkey(event, 'selectToggle') && inGrid(event.target) && selection.cursorKey) {
        event.preventDefault()
        event.stopPropagation()
        selection.toggleCursor()
      } else if (matchesHotkey(event, 'selectAll') && navItems.length > 0) {
        event.preventDefault()
        selection.selectAll()
      } else if (matchesHotkey(event, 'close') && hasSelection) {
        selection.clear()
      } else if (matchesHotkey(event, 'delete')) {
        if (hasSelection) {
          event.preventDefault()
          void handleDeleteSelected()
        } else if (selection.cursorKey?.startsWith('file:')) {
          const file = visibleFiles.find((candidate) => `file:${candidate.id}` === selection.cursorKey)
          if (file) {
            event.preventDefault()
            void handleDeleteFile(file.id)
          }
        }
      } else if (selection.selectedFileIds.length > 0 && matchesHotkey(event, 'move')) {
        event.preventDefault()
        setBulkMoveOpen(true)
      } else if (selection.selectedFileIds.length > 0 && matchesHotkey(event, 'tags')) {
        event.preventDefault()
        setBulkTagsOpen(true)
      } else if (hasSelection && matchesHotkey(event, 'aiTags')) {
        event.preventDefault()
        setBulkAiTagOpen(true)
      } else if (hasSelection && matchesHotkey(event, 'convertFile') && canBulkConvert) {
        event.preventDefault()
        setBulkConvertOpen(true)
      }
    }
    // A button reacts to Space on key *release*; swallow it too, or toggling
    // selection on a focused card would also play it.
    function handleKeyUp(event: KeyboardEvent) {
      if (matchesHotkey(event, 'selectToggle') && inGrid(event.target) && selection.cursorKey && modalCount() === 0) {
        event.preventDefault()
      }
    }
    document.addEventListener('keydown', handleKeyDown, true)
    document.addEventListener('keyup', handleKeyUp, true)
    return () => {
      document.removeEventListener('keydown', handleKeyDown, true)
      document.removeEventListener('keyup', handleKeyUp, true)
    }
  })

  return (
    <div className="library-view">
      {largest && (
        <LargestToolbar
          mode={largest}
          totals={largestList?.totals ?? null}
          onChange={(mode) => onLargestChange?.(mode)}
          onRefresh={() => setReloadTick((tick) => tick + 1)}
          onClose={() => onCloseLargest?.()}
        />
      )}
      {!largest && (
      <div className="library-view__toolbar" ref={toolbarRef}>
        <nav className="library-view__breadcrumb" aria-label={t('library.breadcrumb')} ref={breadcrumbNavRef}>
          <button
            type="button"
            title={withHotkey(t('library.root'), 'rootFolder')}
            onClick={() => onNavigate('')}
          >
            <Home size={14} /> {t('library.root')}
          </button>
          {segments.map((segment, index) => {
            const segmentPath = segments.slice(0, index + 1).join('/')
            const parentPath = segments.slice(0, index).join('/')
            return (
              <span key={segmentPath}>
                <span className="library-view__breadcrumb-sep">/</span>
                <button type="button" onClick={() => onNavigate(segmentPath)}>
                  {segment}
                </button>
                <BreadcrumbSwitcher parentPath={parentPath} currentPath={segmentPath} onSelect={onNavigate} />
              </span>
            )
          })}
          {!activeSearch && (
            <>
              <div className="library-view__quick-filter" ref={quickFilterRef}>
                <button
                  type="button"
                  className="library-view__icon-btn"
                  aria-label={t('library.quickFilterLabel')}
                  title={withHotkey(t('hint.quickFilter'), 'quickFilter')}
                  aria-expanded={quickFilterOpen}
                  onClick={handleQuickFilterToggle}
                >
                  <Search size={16} />
                </button>
                {quickFilterOpen && (
                  <input
                    type="text"
                    className="library-view__quick-filter-input"
                    placeholder={t('library.quickFilterPlaceholder')}
                    value={quickFilterText}
                    onChange={(event) => setQuickFilterText(event.target.value)}
                    autoFocus
                  />
                )}
              </div>
              <button
                type="button"
                className="library-view__icon-btn"
                aria-label={t('library.refreshFolder')}
                title={withHotkey(t('hint.refreshFolder'), 'refresh')}
                onClick={handleManualRefresh}
              >
                <RefreshCcw size={16} className={refreshing || checking ? 'library-view__icon-spin' : undefined} />
              </button>
              {folderCheck && (
                <span
                  className="library-view__folder-check"
                  title={t('library.folderCheckedTitle', { ms: folderCheck.elapsed_ms })}
                >
                  {t('library.folderFileCount', { count: folderCheck.file_count })} •{' '}
                  {formatSize(folderCheck.total_size_bytes)}
                  {folderCheck.status === 'updated' && (
                    <span className="library-view__folder-check-changes">
                      {' '}
                      •{' '}
                      {t('library.folderChanges', {
                        added: folderCheck.added,
                        removed: folderCheck.removed,
                        changed: folderCheck.changed,
                      })}
                    </span>
                  )}
                </span>
              )}
            </>
          )}
        </nav>

        <div
          className={`library-view__toolbar-actions${toolbarWrapped ? ' library-view__toolbar-actions--wrapped' : ''}`}
          ref={toolbarActionsRef}
        >
          <div className="library-view__history" ref={historyRef}>
            <button
              type="button"
              className="library-view__icon-btn library-view__actions-inline--secondary"
              aria-label={t('library.folderNavHistory')}
              title={withHotkey(t('hint.folderHistory'), 'folderHistory')}
              aria-haspopup="menu"
              aria-expanded={historyOpen}
              disabled={recentVisits.length === 0}
              onClick={() => setHistoryOpen((open) => !open)}
            >
              <History size={16} />
            </button>
            {historyOpen && recentVisits.length > 0 && (
              <div className="library-view__history-menu" ref={keepInViewport}>
                <HistoryFolderMenu
                  paths={recentVisits}
                  rootLabel={t('library.root')}
                  onSelect={(path) => {
                    onNavigate(path)
                    setHistoryOpen(false)
                  }}
                />
              </div>
            )}
          </div>

          <span className="library-view__toolbar-divider library-view__actions-inline--secondary" aria-hidden="true" />

          <button
            type="button"
            className="library-view__icon-btn library-view__actions-inline--secondary"
            aria-label={t('library.createFolder')}
            title={withHotkey(t('hint.createFolder'), 'createFolder')}
            onClick={() => setCreateFolderOpen(true)}
          >
            <FolderPlus size={16} />
          </button>

          <button
            type="button"
            className="library-view__icon-btn library-view__actions-inline--secondary"
            aria-label={sortToggleLabel}
            title={withHotkey(sortToggleLabel, 'sort')}
            onClick={() => setSortBy(nextSortBy)}
          >
            <SortIcon size={16} />
          </button>

          <span className="library-view__toolbar-divider library-view__actions-inline" aria-hidden="true" />

          {/* Design System §5 (< 1024px): secondary icon buttons collapse into
              the single overflow menu below; the same actions render inline
              on desktop. */}
          {directoryActions.map((action) => (
            <button
              key={action.key}
              type="button"
              className="library-view__icon-btn library-view__actions-inline"
              aria-label={action.label}
              title={withHotkey(action.hint, action.hotkey)}
              onClick={action.onClick}
            >
              {action.icon}
            </button>
          ))}

          {/* Single "⋮" menu (merges the old separate "⋮"/"..." menus, user
              request): always visible, since it's also the only home for
              rescan/generate-script/delete-orphaned below. History/add
              folder/sort stay reachable here too once their own inline
              buttons collapse under 640px -- listing them unconditionally is
              a small accepted redundancy above that width, in exchange for
              a pure-CSS (no JS width tracking) collapse. */}
          <div className="library-view__overflow" ref={overflowRef}>
            <button
              type="button"
              className="library-view__icon-btn library-view__overflow-trigger"
              aria-label={t('library.moreActions')}
              title={withHotkey(t('hint.moreActions'), 'moreActions')}
              aria-haspopup="menu"
              aria-expanded={overflowOpen}
              onClick={() => setOverflowOpen((open) => !open)}
            >
              <MoreVertical size={16} className={rescanning ? 'library-view__icon-spin' : undefined} />
            </button>
            {overflowOpen && (
              <div className="library-view__overflow-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  className="library-view__overflow-item"
                  disabled={recentVisits.length === 0}
                  onClick={() => {
                    setOverflowOpen(false)
                    setHistoryOpen(true)
                  }}
                >
                  <History size={16} />
                  <span>{t('library.folderNavHistory')}</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="library-view__overflow-item"
                  onClick={() => {
                    setOverflowOpen(false)
                    setCreateFolderOpen(true)
                  }}
                >
                  <FolderPlus size={16} />
                  <span>{t('library.createFolder')}</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="library-view__overflow-item"
                  onClick={() => {
                    setOverflowOpen(false)
                    setSortBy(nextSortBy)
                  }}
                >
                  <SortIcon size={16} />
                  <span>{sortToggleLabel}</span>
                </button>
                {overflowActions.map((action) => (
                  <button
                    key={action.key}
                    type="button"
                    role="menuitem"
                    className="library-view__overflow-item"
                    disabled={action.key.startsWith('rescan') && rescanning}
                    onClick={() => {
                      action.onClick()
                      setOverflowOpen(false)
                    }}
                  >
                    {action.icon}
                    <span>{action.label}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
      )}

      {activeSearch && (
        <div className="library-view__search-banner">
          <span>{t('library.searchResultsFor', { query: activeSearch.label })}</span>
          <button
            type="button"
            className="library-view__icon-btn"
            aria-label={t('hint.clearSearch')}
            title={withHotkey(t('hint.clearSearch'), 'close')}
            onClick={onClearSearch}
          >
            <X size={14} />
          </button>
        </div>
      )}

      {activeSearch ? (
        <SearchResults
          activeSearch={activeSearch}
          sortBy={sortBy}
          reloadTick={reloadTick}
          onSearch={onSearch}
          onOpenDirectory={(dirPath) => {
            onClearSearch()
            onNavigate(dirPath)
          }}
          onPlayFile={(file) => {
            if (file.is_video_supported) {
              recordRecentlyViewed(file.id)
            }
            setPlayingFile(file)
          }}
          onInfoFile={setInfoFile}
          onDeleteFile={(fileId) => void handleDeleteFile(fileId)}
          onToggleFavoriteDirectory={(dirPath, favorite) => void handleToggleFavoriteFolder(dirPath, favorite)}
          onDeleteDirectory={(dirPath) => void handleDeleteFolder(dirPath)}
          onFilesChanged={setSearchFiles}
        />
      ) : (
        <>
          {showScanningState && <p className="library-view__message">{t('library.scanning')}</p>}

          {error && !showScanningState && (
            <p className="library-view__message library-view__message--error">
              {t('library.loadError', { message: error })}
            </p>
          )}

          {!error && !data && <p className="library-view__message">{t('library.loading')}</p>}

          {data && data.directories.length === 0 && data.files.length === 0 && (
            <p className="library-view__message">{t(largest ? 'largest.empty' : 'library.empty')}</p>
          )}

          {data &&
            (data.directories.length > 0 || data.files.length > 0) &&
            quickFilterQuery &&
            visibleDirectories.length === 0 &&
            visibleFiles.length === 0 && (
              <p className="library-view__message">{t('library.quickFilterNoMatches')}</p>
            )}

          {hasSelection && (
            <SelectionBar
              fileCount={selection.selectedFileIds.length}
              folderCount={selection.selectedDirPaths.length}
              busy={bulkBusy}
              status={bulkStatus}
              canConvert={canBulkConvert}
              onTags={() => setBulkTagsOpen(true)}
              onAiTags={() => setBulkAiTagOpen(true)}
              onConvert={() => setBulkConvertOpen(true)}
              onMove={() => setBulkMoveOpen(true)}
              onDelete={() => void handleDeleteSelected()}
              onClear={selection.clear}
            />
          )}

          {data && (visibleDirectories.length > 0 || visibleFiles.length > 0) && (
            <div className="library-view__grid" ref={gridRef}>
              {visibleDirectories.map((dir) => (
                <FolderCard
                  key={dir.path}
                  cursor={selection.cursorKey === `dir:${dir.path}`}
                  selected={selection.selectedDirs.has(dir.path)}
                  selectionActive={hasSelection}
                  onToggleSelect={() => selection.toggleDir(dir.path)}
                  onSelectRange={() => selection.selectRangeTo(`dir:${dir.path}`)}
                  dir={dir}
                  onOpen={() => onNavigate(dir.path)}
                  onToggleFavorite={() => void handleToggleFavoriteFolder(dir.path, !dir.is_favorite)}
                  onDelete={() => void handleDeleteFolder(dir.path)}
                />
              ))}
              {visibleFiles.map((file) => (
                <FileCard
                  key={file.id}
                  file={file}
                  selected={selection.selected.has(file.id)}
                  selectionActive={hasSelection}
                  cursor={selection.cursorKey === `file:${file.id}`}
                  converting={converting?.get(file.id)}
                  convertedCheck={largestList?.checkedIds.has(file.id)}
                  onToggleSelect={() => selection.toggleFile(file.id)}
                  onSelectRange={() => selection.selectRangeTo(`file:${file.id}`)}
                  onPlay={() => openPlay(file)}
                  onInfo={() => {
                    recordRecentFolder(path)
                    setInfoFile(file)
                  }}
                  onDelete={() => void handleDeleteFile(file.id)}
                  onConvert={largest ? () => setConvertFile(file) : undefined}
                />
              ))}
            </div>
          )}
        </>
      )}

      {bulkTagsOpen && (
        <BulkTagDialog
          fileIds={selection.selectedFileIds}
          onClose={() => setBulkTagsOpen(false)}
          onDone={() => setReloadTick((tick) => tick + 1)}
        />
      )}

      {bulkConvertOpen && (
        <ConvertDirectoryDialog
          path={path}
          fileIds={selectedFiles.filter((file) => file.is_video_supported).map((file) => file.id)}
          directoryPaths={selection.selectedDirPaths}
          onClose={() => setBulkConvertOpen(false)}
          onStarted={refreshJobs}
        />
      )}

      {bulkAiTagOpen && (
        <TagDirectoryDialog
          path={path}
          fileIds={selection.selectedFileIds}
          directoryPaths={selection.selectedDirPaths}
          onClose={() => setBulkAiTagOpen(false)}
          onStarted={refreshJobs}
        />
      )}

      {bulkMoveOpen && (
        <MoveFilesDialog
          files={selectedFiles}
          currentPath={path}
          onClose={() => setBulkMoveOpen(false)}
          onMoved={() => setReloadTick((tick) => tick + 1)}
        />
      )}

      {convertDirOpen && (
        <ConvertDirectoryDialog
          path={path}
          onClose={() => setConvertDirOpen(false)}
          onStarted={refreshJobs}
        />
      )}

      {convertFile && (
        <FileConvertModal
          file={convertFile}
          onClose={() => setConvertFile(null)}
          onStarted={refreshJobs}
        />
      )}

      {tuneFile && tuneFile.is_image_supported && (
        <ImageTuneModal
          file={tuneFile}
          onClose={() => setTuneFile(null)}
          onApplied={() => setReloadTick((tick) => tick + 1)}
        />
      )}

      {tuneFile && !tuneFile.is_image_supported && (
        <FileTuneModal
          file={tuneFile}
          onClose={() => setTuneFile(null)}
          onStarted={refreshJobs}
        />
      )}

      {previewDirOpen && (
        <PreviewDirectoryDialog
          path={path}
          onClose={() => setPreviewDirOpen(false)}
          onStarted={refreshJobs}
        />
      )}

      {tagDirOpen && (
        <TagDirectoryDialog
          path={path}
          onClose={() => setTagDirOpen(false)}
          onStarted={refreshJobs}
        />
      )}

      {generateScriptOpen && (
        <GenerateScriptDialog path={path} onClose={() => setGenerateScriptOpen(false)} />
      )}

      {splitByDateOpen && (
        <SplitByDateDialog
          path={path}
          onClose={() => setSplitByDateOpen(false)}
          onStarted={refreshJobs}
        />
      )}

      {orphanedPreviewsOpen && (
        <OrphanedPreviewsDialog
          path={path}
          onClose={() => setOrphanedPreviewsOpen(false)}
          onDeleted={() => setReloadTick((tick) => tick + 1)}
        />
      )}

      {trashOpen && (
        <TrashDialog
          onClose={() => setTrashOpen(false)}
          onRestored={() => {
            setReloadTick((tick) => tick + 1)
            window.dispatchEvent(new Event('tune-previews-changed'))
          }}
        />
      )}

      {playingFile && playingFile.is_video_supported && (
        <PlaybackModal
          file={playingFile}
          onClose={closePlayback}
          onMoved={handleMovedFromViewer}
          onOpenInfo={openInfoFromPlayback}
          onDelete={() => void handleDeleteFromViewer(playingFile.id)}
          onTagAdded={() => {
            playingTagsChangedRef.current = true
          }}
          hasPrev={playingIndex > 0}
          hasNext={playingIndex >= 0 && playingIndex < visibleFiles.length - 1}
          onPrev={() => goToPlayingOffset(-1)}
          onNext={() => goToPlayingOffset(1)}
        />
      )}
      {playingFile && !playingFile.is_video_supported && (
        <ImageViewerModal
          file={playingFile}
          onClose={closePlayback}
          onMoved={handleMovedFromViewer}
          onOpenInfo={openInfoFromPlayback}
          onDelete={() => void handleDeleteFromViewer(playingFile.id)}
          onTagAdded={() => {
            playingTagsChangedRef.current = true
          }}
          hasPrev={playingIndex > 0}
          hasNext={playingIndex >= 0 && playingIndex < visibleFiles.length - 1}
          onPrev={() => goToPlayingOffset(-1)}
          onNext={() => goToPlayingOffset(1)}
        />
      )}
      {similarFile && <SimilarFilesModal file={similarFile} onClose={() => setSimilarFile(null)} />}
      {tagLabFile && (
        <TagLabModal
          file={tagLabFile}
          onClose={() => setTagLabFile(null)}
          onApplied={() => {
            setTagLabFile(null)
            setReloadTick((tick) => tick + 1)
          }}
          hasPrev={tagLabIndex > 0}
          hasNext={tagLabIndex >= 0 && tagLabIndex < visibleFiles.length - 1}
          onPrev={() => goToTagLabOffset(-1)}
          onNext={() => goToTagLabOffset(1)}
        />
      )}
      {tagTuneFile && <TagBenchmarkModal file={tagTuneFile} onClose={() => setTagTuneFile(null)} />}
      {infoFile && (
        <FileInfoPanel
          file={infoFile}
          previewing={previewingFileId === infoFile.id}
          onClose={closeInfoPanel}
          onPreview={() => void handlePreviewFile(infoFile.id)}
          onTag={() => {
            setTagLabFile(infoFile)
            closeInfoPanel()
          }}
          onTagTune={() => {
            setTagTuneFile(infoFile)
            closeInfoPanel()
          }}
          onConvert={() => {
            setConvertFile(infoFile)
            closeInfoPanel()
          }}
          onTune={() => {
            setTuneFile(infoFile)
            closeInfoPanel()
          }}
          onSimilar={() => {
            setSimilarFile(infoFile)
            closeInfoPanel()
          }}
          onDelete={() => void handleDeleteFile(infoFile.id)}
          onMove={() => {
            setMoveFile(infoFile)
            closeInfoPanel()
          }}
          onMoved={handleMoved}
          onOpenPlayback={openPlaybackFromInfo}
          onTagsChanged={() => {
            infoTagsChangedRef.current = true
          }}
          onFileRefreshed={(updated) => {
            setInfoFile(updated)
            setReloadTick((tick) => tick + 1)
          }}
          hasPrev={infoIndex > 0}
          hasNext={infoIndex >= 0 && infoIndex < visibleFiles.length - 1}
          onPrev={() => goToInfoOffset(-1)}
          onNext={() => goToInfoOffset(1)}
        />
      )}

      {createFolderOpen && (
        <CreateFolderDialog
          parentPath={path}
          onClose={() => setCreateFolderOpen(false)}
          onCreated={() => {
            setCreateFolderOpen(false)
            setReloadTick((tick) => tick + 1)
          }}
        />
      )}

      {moveFile && (
        <MoveFileDialog
          file={moveFile}
          currentPath={path}
          onClose={() => setMoveFile(null)}
          onMoved={() => {
            setMoveFile(null)
            setReloadTick((tick) => tick + 1)
          }}
        />
      )}
    </div>
  )
}

