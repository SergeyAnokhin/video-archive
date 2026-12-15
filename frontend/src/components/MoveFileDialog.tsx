import { ChevronRight, Folder, FolderInput, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api, ApiError, tryApi } from '../api/client'
import type { DirectoryEntry, FileEntry } from '../types/api'
import { recordFolderVisit, recordRecentFolder } from '../utils/recentFolders'
import { getMoveConflict, MoveConflictDialog, type MoveConflict } from './MoveConflictDialog'
import './ConvertDialog.css'
import './MoveFileDialog.css'

interface MoveFileDialogProps {
  file: FileEntry
  currentPath: string
  onClose: () => void
  onMoved: () => void
}

export function MoveFileDialog({ file, currentPath, onClose, onMoved }: MoveFileDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const [selected, setSelected] = useState(currentPath)
  const [moving, setMoving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState<MoveConflict | null>(null)

  async function handleMove() {
    setMoving(true)
    setError(null)
    try {
      await api(`/api/files/${file.id}/move`, {
        method: 'POST',
        body: { target_directory: selected },
      })
      recordFolderVisit(selected)
      recordRecentFolder(selected)
      onMoved()
    } catch (rawErr) {
      const moveConflict = getMoveConflict(rawErr)
      if (moveConflict) {
        setConflict(moveConflict)
        return
      }
      const code = rawErr instanceof ApiError ? rawErr.code : undefined
      const err = code === 'same_location' ? new Error(t('library.moveFileSameLocation')) : rawErr
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setMoving(false)
    }
  }

  return (
    <div className="convert-dialog-overlay" onClick={onClose}>
      <div
        className="convert-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('library.moveFileTitle', { name: file.file_name })}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{t('library.moveFileTitle', { name: file.file_name })}</h2>
        <p className="convert-dialog__hint">{t('library.moveFileHint')}</p>

        <div className="move-file-dialog__tree">
          <DirectoryTreeNode path="" name={t('library.root')} depth={0} selected={selected} onSelect={setSelected} />
        </div>

        <p className="convert-dialog__hint">
          {t('library.moveFileSelected', { path: selected || t('library.root') })}
        </p>

        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="convert-dialog__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={handleMove}
            disabled={moving || selected === currentPath}
          >
            <FolderInput size={14} /> {t('library.moveFileConfirm')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={onClose}>
            <X size={14} /> {t('convertDialog.cancel')}
          </button>
        </div>
      </div>
      {conflict && (
        <MoveConflictDialog
          fileId={file.id}
          targetDirectory={selected}
          conflict={conflict}
          onResolved={() => {
            recordFolderVisit(selected)
            recordRecentFolder(selected)
            onMoved()
          }}
          onCancel={() => setConflict(null)}
        />
      )}
    </div>
  )
}

interface DirectoryTreeNodeProps {
  path: string
  name: string
  depth: number
  selected: string
  onSelect: (path: string) => void
}

export function DirectoryTreeNode({ path, name, depth, selected, onSelect }: DirectoryTreeNodeProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(depth === 0)
  const [children, setChildren] = useState<DirectoryEntry[] | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!expanded || children !== null) {
      return
    }
    let cancelled = false
    setLoading(true)
    tryApi<{ directories: DirectoryEntry[] }>(`/api/directories/children?path=${encodeURIComponent(path)}`)
      .then((json) => {
        if (!cancelled) {
          setChildren(json?.directories ?? [])
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [expanded, children, path])

  return (
    <div className="move-file-dialog__node">
      <div className="move-file-dialog__row" style={{ paddingLeft: depth * 16 }}>
        <button
          type="button"
          className="move-file-dialog__expand"
          onClick={() => setExpanded((value) => !value)}
          aria-label={t(expanded ? 'library.collapseFolder' : 'library.expandFolder')}
        >
          <ChevronRight size={14} className={expanded ? 'move-file-dialog__expand-icon--open' : undefined} />
        </button>
        <button
          type="button"
          className={`move-file-dialog__label ${selected === path ? 'move-file-dialog__label--selected' : ''}`}
          onClick={() => onSelect(path)}
        >
          <Folder size={14} /> {name}
        </button>
      </div>
      {expanded && (
        <div className="move-file-dialog__children">
          {loading && <p className="move-file-dialog__loading">…</p>}
          {children?.map((dir) => (
            <DirectoryTreeNode
              key={dir.path}
              path={dir.path}
              name={dir.name}
              depth={depth + 1}
              selected={selected}
              onSelect={onSelect}
            />
          ))}
        </div>
      )}
    </div>
  )
}
