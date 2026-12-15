import { Play, X } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api } from '../api/client'
import './ConvertDialog.css'

interface TagDirectoryDialogProps {
  path: string
  /** Tag exactly these files (library multi-select) instead of the folder. */
  fileIds?: string[]
  /** ...together with every file under these folders. */
  directoryPaths?: string[]
  onClose: () => void
  onStarted: () => void
}

export function TagDirectoryDialog({ path, fileIds, directoryPaths, onClose, onStarted }: TagDirectoryDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const [skipProcessed, setSkipProcessed] = useState(true)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const picked = fileIds !== undefined || directoryPaths !== undefined
  const fileCount = fileIds?.length ?? 0
  const folderCount = directoryPaths?.length ?? 0
  const title = picked
    ? t('selection.aiTagTitle', { count: fileCount + folderCount })
    : t('tagDialog.directoryTitle')

  async function handleStart() {
    setStarting(true)
    setError(null)
    try {
      await api(picked ? '/api/jobs/tag-files' : '/api/jobs/tag-directory', {
        method: 'POST',
        body: picked
          ? { file_ids: fileIds ?? [], directory_paths: directoryPaths ?? [], skip_processed: skipProcessed }
          : { path, skip_processed: skipProcessed },
      })
      onStarted()
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setStarting(false)
    }
  }

  return (
    <div className="convert-dialog-overlay" onClick={onClose}>
      <div
        className="convert-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{title}</h2>
        <p className="convert-dialog__hint">
          {picked
            ? t('selection.aiTagScope', { files: fileCount, folders: folderCount })
            : t('convertDialog.scopePath', { path: path || t('library.root') })}
        </p>

        <label className="convert-dialog__checkbox">
          <input
            type="checkbox"
            checked={skipProcessed}
            onChange={(event) => setSkipProcessed(event.target.checked)}
          />
          {t('tagDialog.skipProcessed')}
        </label>

        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="convert-dialog__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={handleStart}
            disabled={starting}
          >
            <Play size={14} /> {t('convertDialog.start')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={onClose}>
            <X size={14} /> {t('convertDialog.cancel')}
          </button>
        </div>
      </div>
    </div>
  )
}
