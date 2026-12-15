import { FolderInput, X } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api } from '../api/client'
import type { FileEntry } from '../types/api'
import { recordFolderVisit, recordRecentFolder } from '../utils/recentFolders'
import { getMoveConflict } from './MoveConflictDialog'
import { DirectoryTreeNode } from './MoveFileDialog'
import './ConvertDialog.css'
import './MoveFileDialog.css'

interface MoveFilesDialogProps {
  files: FileEntry[]
  currentPath: string
  onClose: () => void
  /** Called once the moves finished (even partly) so the listing can reload. */
  onMoved: () => void
}

interface MoveOutcome {
  moved: number
  /** A file with the same name already sits in the destination: left where it is. */
  skipped: number
  failed: number
}

/**
 * Group counterpart of `MoveFileDialog`. A name collision is never resolved
 * silently here (replace/delete is a per-file decision): that file stays put
 * and is counted, so move it on its own to choose.
 */
export function MoveFilesDialog({ files, currentPath, onClose, onMoved }: MoveFilesDialogProps) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState(currentPath)
  const [progress, setProgress] = useState<number | null>(null)
  const [outcome, setOutcome] = useState<MoveOutcome | null>(null)

  const moving = progress !== null
  useEscapeClose(() => {
    if (!moving) {
      onClose()
    }
  })

  async function handleMove() {
    const result: MoveOutcome = { moved: 0, skipped: 0, failed: 0 }
    setProgress(0)
    for (const [index, file] of files.entries()) {
      try {
        await api(`/api/files/${file.id}/move`, { method: 'POST', body: { target_directory: selected } })
        result.moved += 1
      } catch (err) {
        if (getMoveConflict(err)) {
          result.skipped += 1
        } else {
          result.failed += 1
        }
      }
      setProgress(index + 1)
    }
    if (result.moved > 0) {
      recordFolderVisit(selected)
      recordRecentFolder(selected)
    }
    onMoved()
    if (result.skipped === 0 && result.failed === 0) {
      onClose()
      return
    }
    setProgress(null)
    setOutcome(result)
  }

  return (
    <div className="convert-dialog-overlay" onClick={moving ? undefined : onClose}>
      <div
        className="convert-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('selection.moveTitle', { count: files.length })}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{t('selection.moveTitle', { count: files.length })}</h2>

        {outcome ? (
          <>
            <p className="convert-dialog__hint">{t('selection.moveMoved', { count: outcome.moved })}</p>
            {outcome.skipped > 0 && (
              <p className="convert-dialog__hint convert-dialog__hint--warning">
                {t('selection.moveSkipped', { count: outcome.skipped })}
              </p>
            )}
            {outcome.failed > 0 && (
              <p className="convert-dialog__hint convert-dialog__hint--error">
                {t('selection.moveFailed', { count: outcome.failed })}
              </p>
            )}
            <div className="convert-dialog__actions">
              <button type="button" className="convert-dialog__button" onClick={onClose}>
                <X size={14} /> {t('convertDialog.close')}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="convert-dialog__hint">{t('library.moveFileHint')}</p>
            <div className="move-file-dialog__tree">
              <DirectoryTreeNode path="" name={t('library.root')} depth={0} selected={selected} onSelect={setSelected} />
            </div>
            <p className="convert-dialog__hint">
              {t('library.moveFileSelected', { path: selected || t('library.root') })}
            </p>
            {moving && (
              <p className="convert-dialog__hint">
                {t('selection.moveProgress', { done: progress, total: files.length })}
              </p>
            )}
            <div className="convert-dialog__actions">
              <button
                type="button"
                className="convert-dialog__button convert-dialog__button--primary"
                onClick={() => void handleMove()}
                disabled={moving || selected === currentPath}
              >
                <FolderInput size={14} /> {t('library.moveFileConfirm')}
              </button>
              <button type="button" className="convert-dialog__button" onClick={onClose} disabled={moving}>
                <X size={14} /> {t('convertDialog.cancel')}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
