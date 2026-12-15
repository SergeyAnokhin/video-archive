import { Film, Loader2, Trash2, Wand2, SlidersHorizontal, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { tryApi } from '../api/client'
import { useJobs } from '../context/JobsContext'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { useLibrarySelection } from '../hooks/useLibrarySelection'
import {
  MAX_LOADED,
  PAGE_SIZE,
  convertActivitySignature,
  convertibleIds,
  reloadLimit,
  sizeShare,
  type LargestFile,
  type LargestFilesResponse,
  type LargestKind,
} from '../utils/largestFiles'
import { dirname, formatDuration, formatSize } from '../utils/format'
import { isTypingTarget, matchesHotkey, withHotkey } from '../utils/hotkeys'
import { fileCollageUrl, fileGifUrl } from '../utils/previewUrl'
import { cursorMoveForCode, type NavItem } from '../utils/selection'
import { ConvertDirectoryDialog } from './ConvertDirectoryDialog'
import { FileTuneModal } from './FileTuneModal'
import { ImageTuneModal } from './ImageTuneModal'
import './ConvertDialog.css'
import './LargestFilesView.css'

const KINDS: LargestKind[] = ['all', 'video', 'image']

interface LargestFilesViewProps {
  onClose: () => void
}

/** Disk-usage screen: every video and photo of the source, biggest first, with group convert / trash. */
export function LargestFilesView({ onClose }: LargestFilesViewProps) {
  const { t } = useTranslation()
  const { jobs, jobItemsById, refresh: refreshJobs } = useJobs()
  const [kind, setKind] = useState<LargestKind>('all')
  const [files, setFiles] = useState<LargestFile[]>([])
  const [totals, setTotals] = useState<{ total: number; sizeBytes: number } | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<{ text: string; error?: boolean } | null>(null)
  const [convertOpen, setConvertOpen] = useState(false)
  const [tuneFile, setTuneFile] = useState<LargestFile | null>(null)
  const rowRefs = useRef(new Map<string, HTMLDivElement>())
  const filesRef = useRef(files)
  filesRef.current = files
  const kindRef = useRef(kind)
  kindRef.current = kind
  const requestRef = useRef(0)
  useEscapeClose(onClose)

  const items = useMemo<NavItem[]>(
    () => files.map((file) => ({ key: `file:${file.id}`, kind: 'file', id: file.id })),
    [files],
  )
  const selection = useLibrarySelection(items)
  const selectedSet = useMemo(() => new Set(selection.selectedFileIds), [selection.selectedFileIds])
  const selectedFiles = files.filter((file) => selectedSet.has(file.id))
  const selectedBytes = selectedFiles.reduce((sum, file) => sum + (file.size_bytes ?? 0), 0)
  const videoIds = convertibleIds(files, selectedSet)
  const cursorFile = files.find((file) => `file:${file.id}` === selection.cursorKey) ?? null
  // Tune acts on one file: the single selected one, else the one under the cursor.
  const tuneTarget = selectedFiles.length === 1 ? selectedFiles[0] : selectedFiles.length === 0 ? cursorFile : null
  const dialogOpen = convertOpen || tuneFile !== null

  // `append` adds the next page; otherwise the first `limit` rows replace the list.
  async function load(options: { kind: LargestKind; offset: number; limit: number; append?: boolean }) {
    const request = ++requestRef.current
    const query = `kind=${options.kind}&offset=${options.offset}&limit=${options.limit}`
    const data = await tryApi<LargestFilesResponse>(`/api/largest-files?${query}`)
    if (request !== requestRef.current) {
      return
    }
    if (!data) {
      setLoadFailed(true)
      return
    }
    setLoadFailed(false)
    setTotals({ total: data.total, sizeBytes: data.total_size_bytes })
    setFiles((current) => {
      if (!options.append) {
        return data.files
      }
      const known = new Set(current.map((file) => file.id))
      return [...current, ...data.files.filter((file) => !known.has(file.id))]
    })
  }

  // The filter changes the list in place (the old rows stay until the new ones arrive).
  useEffect(() => {
    void load({ kind, offset: 0, limit: PAGE_SIZE })
  }, [kind])

  function reload() {
    return load({ kind: kindRef.current, offset: 0, limit: reloadLimit(filesRef.current.length) })
  }

  // Sizes change while a convert job works: reload when one starts, finishes a
  // file, or ends -- the job list is polled, so no manual refresh is needed.
  const activity = convertActivitySignature(jobs, jobItemsById)
  const lastActivity = useRef(activity)
  useEffect(() => {
    if (lastActivity.current !== activity) {
      lastActivity.current = activity
      void reload()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activity])

  async function trashSelection() {
    const ids = selectedFiles.length > 0 ? selectedFiles.map((file) => file.id) : cursorFile ? [cursorFile.id] : []
    if (ids.length === 0 || busy) {
      return
    }
    setBusy(true)
    let failed = 0
    for (const [index, id] of ids.entries()) {
      setStatus({ text: t('selection.deleting', { done: index, total: ids.length }) })
      if ((await tryApi(`/api/files/${id}`, { method: 'DELETE' })) === null) {
        failed += 1
      }
    }
    setStatus(
      failed > 0
        ? { text: t('selection.deletedPartly', { deleted: ids.length - failed, failed }), error: true }
        : null,
    )
    selection.clear()
    setBusy(false)
    await reload()
  }

  // Keyboard, as in the library grid: arrows / Home / End move the cursor
  // (Shift extends the selection), Space toggles, Ctrl+A selects all, Del trashes,
  // C converts the selected videos, E tunes one file.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || dialogOpen || isTypingTarget(event.target) || files.length === 0) {
        return
      }
      const move = cursorMoveForCode(event.code)
      if (move && !event.ctrlKey && !event.altKey && !event.metaKey && move !== 'left' && move !== 'right') {
        event.preventDefault()
        selection.moveCursor(move, 1, event.shiftKey)
      } else if (matchesHotkey(event, 'selectToggle') && selection.cursorKey) {
        event.preventDefault()
        selection.toggleCursor()
      } else if (matchesHotkey(event, 'selectAll')) {
        event.preventDefault()
        selection.selectAll()
      } else if (matchesHotkey(event, 'delete')) {
        event.preventDefault()
        void trashSelection()
      } else if (matchesHotkey(event, 'convertFile') && videoIds.length > 0) {
        event.preventDefault()
        setConvertOpen(true)
      } else if (matchesHotkey(event, 'tuneFile') && tuneTarget) {
        event.preventDefault()
        setTuneFile(tuneTarget)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  })

  useEffect(() => {
    if (selection.cursorKey) {
      rowRefs.current.get(selection.cursorKey)?.scrollIntoView({ block: 'nearest' })
    }
  }, [selection.cursorKey])

  function handleRowClick(event: React.MouseEvent, file: LargestFile) {
    if (event.shiftKey) {
      selection.selectRangeTo(`file:${file.id}`)
    } else if (event.ctrlKey || event.metaKey) {
      selection.toggleFile(file.id)
    } else {
      selection.clear()
      selection.toggleFile(file.id)
    }
  }

  const maxBytes = files[0]?.size_bytes ?? 0
  const canLoadMore = totals !== null && files.length < totals.total && files.length < MAX_LOADED

  return createPortal(
    <div className="largest-overlay" role="dialog" aria-modal="true" aria-label={t('largest.title')}>
      <div className="largest">
        <header className="largest__header">
          <h2 className="largest__title">{t('largest.title')}</h2>
          <button
            type="button"
            className="largest__icon-btn"
            aria-label={t('largest.close')}
            title={withHotkey(t('largest.close'), 'close')}
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </header>

        <div className="largest__controls">
          <div className="largest__kinds" role="group" aria-label={t('largest.kindGroup')}>
            {KINDS.map((value) => (
              <button
                key={value}
                type="button"
                className={`largest__kind${kind === value ? ' largest__kind--active' : ''}`}
                aria-pressed={kind === value}
                onClick={() => setKind(value)}
              >
                {t(`largest.kind.${value}`)}
              </button>
            ))}
          </div>
          {totals && (
            <span className="largest__summary">
              {t('largest.summary', { count: totals.total, size: formatSize(totals.sizeBytes) })}
            </span>
          )}
        </div>

        {(selectedFiles.length > 0 || status) && (
          <div className="largest__selection" role="toolbar" aria-label={t('selection.toolbar')}>
            <span className="largest__selection-count">
              {selectedFiles.length > 0
                ? t('largest.selected', { count: selectedFiles.length, size: formatSize(selectedBytes) })
                : ''}
            </span>
            {videoIds.length > 0 && (
              <button
                type="button"
                className="convert-dialog__button"
                title={withHotkey(t('largest.convertHint'), 'convertFile')}
                disabled={busy}
                onClick={() => setConvertOpen(true)}
              >
                <Wand2 size={14} /> {t('selection.convert')}
              </button>
            )}
            {selectedFiles.length === 1 && (
              <button
                type="button"
                className="convert-dialog__button"
                title={withHotkey(t('largest.tuneHint'), 'tuneFile')}
                disabled={busy}
                onClick={() => setTuneFile(selectedFiles[0])}
              >
                <SlidersHorizontal size={14} /> {t('largest.tune')}
              </button>
            )}
            {selectedFiles.length > 0 && (
              <button
                type="button"
                className="convert-dialog__button"
                title={withHotkey(t('hint.selectionDelete'), 'delete')}
                disabled={busy}
                onClick={() => void trashSelection()}
              >
                {busy ? <Loader2 size={14} /> : <Trash2 size={14} />} {t('selection.delete')}
              </button>
            )}
            {selectedFiles.length > 0 && (
              <button
                type="button"
                className="convert-dialog__button convert-dialog__button--icon"
                aria-label={t('selection.clear')}
                title={t('hint.selectionClear')}
                onClick={selection.clear}
              >
                <X size={14} />
              </button>
            )}
            {status && (
              <p className={`largest__status${status.error ? ' largest__status--error' : ''}`}>{status.text}</p>
            )}
          </div>
        )}

        <div className="largest__list">
          {loadFailed && <p className="largest__empty">{t('largest.loadFailed')}</p>}
          {!loadFailed && totals && files.length === 0 && <p className="largest__empty">{t('largest.empty')}</p>}
          {files.map((file) => {
            const key = `file:${file.id}`
            const selected = selectedSet.has(file.id)
            const folder = dirname(file.relative_path)
            const resolution = file.width && file.height ? `${file.width}×${file.height}` : null
            return (
              <div
                key={file.id}
                ref={(element) => {
                  if (element) rowRefs.current.set(key, element)
                  else rowRefs.current.delete(key)
                }}
                className={`largest__row${selected ? ' largest__row--selected' : ''}${
                  selection.cursorKey === key ? ' largest__row--cursor' : ''
                }`}
                onClick={(event) => handleRowClick(event, file)}
              >
                <input
                  type="checkbox"
                  tabIndex={-1}
                  checked={selected}
                  aria-label={t('selection.select')}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={(event) => {
                    event.stopPropagation()
                    if (event.shiftKey) selection.selectRangeTo(key)
                    else selection.toggleFile(file.id)
                  }}
                  onChange={() => undefined}
                />
                <div className="largest__thumb">
                  <Thumbnail file={file} />
                </div>
                <div>
                  <p className="largest__name" title={file.relative_path}>
                    {file.file_name}
                  </p>
                  <p className="largest__folder" title={folder}>
                    {folder || t('library.root')}
                  </p>
                </div>
                <div className="largest__meta">
                  {resolution && <span>{resolution}</span>}
                  {file.is_video_supported && file.video_codec && <span>{file.video_codec}</span>}
                  {file.is_video_supported && file.duration_seconds ? (
                    <span>{formatDuration(file.duration_seconds)}</span>
                  ) : null}
                </div>
                <div className="largest__size">
                  <span>{formatSize(file.size_bytes ?? 0)}</span>
                  <div className="largest__bar">
                    <div style={{ width: `${sizeShare(file.size_bytes ?? 0, maxBytes)}%` }} />
                  </div>
                </div>
              </div>
            )
          })}
          {canLoadMore && (
            <button
              type="button"
              className="largest__more"
              onClick={() => void load({ kind, offset: files.length, limit: PAGE_SIZE, append: true })}
            >
              {t('largest.showMore', { count: Math.min(PAGE_SIZE, totals.total - files.length) })}
            </button>
          )}
        </div>

        <footer className="largest__footer">{t('largest.keys')}</footer>
      </div>

      {convertOpen && (
        <ConvertDirectoryDialog
          path=""
          fileIds={videoIds}
          directoryPaths={[]}
          onClose={() => setConvertOpen(false)}
          onStarted={() => void refreshJobs()}
        />
      )}
      {tuneFile && tuneFile.is_image_supported && (
        <ImageTuneModal file={tuneFile} onClose={() => setTuneFile(null)} onApplied={() => void reload()} />
      )}
      {tuneFile && !tuneFile.is_image_supported && (
        <FileTuneModal file={tuneFile} onClose={() => setTuneFile(null)} onStarted={() => void refreshJobs()} />
      )}
    </div>,
    document.body,
  )
}

function Thumbnail({ file }: { file: LargestFile }) {
  const [broken, setBroken] = useState(0)
  if (file.is_image_supported && !file.is_video_supported) {
    return <img src={`/api/files/${file.id}/stream`} alt="" className="largest__thumb-img" loading="lazy" />
  }
  if (!file.has_preview_asset || broken >= 2) {
    return <Film size={28} />
  }
  return (
    <img
      src={broken === 0 ? fileGifUrl(file) : fileCollageUrl(file)}
      alt=""
      className="largest__thumb-img"
      loading="lazy"
      onError={() => setBroken((value) => value + 1)}
    />
  )
}
