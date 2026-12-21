import { Play, X } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { useConversionProfiles } from '../context/ConversionProfilesContext'
import { api } from '../api/client'
import type { ConversionMode } from '../types/api'
import { ExecutionTargetSelect } from './ExecutionTargetSelect'
import { useExecutionTarget } from '../hooks/useExecutionTarget'
import './ConvertDialog.css'

interface ConvertDirectoryDialogProps {
  path: string
  /** Convert exactly these files (library multi-select) instead of the folder. */
  fileIds?: string[]
  /** ...together with every video under these folders. */
  directoryPaths?: string[]
  onClose: () => void
  onStarted: () => void
}

export function ConvertDirectoryDialog({ path, fileIds, directoryPaths, onClose, onStarted }: ConvertDirectoryDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const { profiles } = useConversionProfiles()
  const [profileId, setProfileId] = useState(profiles.find((p) => p.is_default)?.id ?? profiles[0]?.id ?? '')
  const [mode, setMode] = useState<ConversionMode>('production')
  const [skipProcessed, setSkipProcessed] = useState(true)
  const { target, setTarget, hasWorkers, effective } = useExecutionTarget()
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const picked = fileIds !== undefined || directoryPaths !== undefined
  const fileCount = fileIds?.length ?? 0
  const folderCount = directoryPaths?.length ?? 0
  const title = picked
    ? t('selection.convertTitle', { count: fileCount + folderCount })
    : t('convertDialog.directoryTitle')

  async function handleStart() {
    setStarting(true)
    setError(null)
    try {
      await api(picked ? '/api/jobs/convert-files' : '/api/jobs/convert-directory', {
        method: 'POST',
        body: picked
          ? {
              file_ids: fileIds ?? [],
              directory_paths: directoryPaths ?? [],
              profile_id: profileId,
              mode,
              skip_processed: skipProcessed,
              execution: effective,
            }
          : { path, profile_id: profileId, mode, skip_processed: skipProcessed, execution: effective },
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
            ? t('selection.convertScope', { files: fileCount, folders: folderCount })
            : t('convertDialog.scopePath', { path: path || t('library.root') })}
        </p>

        {profiles.length === 0 ? (
          <p className="convert-dialog__hint convert-dialog__hint--warning">
            {t('convertDialog.noProfiles')}
          </p>
        ) : (
          <>
            <label className="convert-dialog__label">
              {t('convertDialog.profile')}
              <select
                className="convert-dialog__input"
                value={profileId}
                onChange={(event) => setProfileId(event.target.value)}
              >
                {profiles.map((profile) => (
                  <option key={profile.id} value={profile.id}>
                    {profile.name}
                  </option>
                ))}
              </select>
            </label>

            <fieldset className="convert-dialog__fieldset">
              <legend>{t('convertDialog.mode')}</legend>
              <label className="convert-dialog__radio">
                <input
                  type="radio"
                  checked={mode === 'production'}
                  onChange={() => setMode('production')}
                />
                {t('convertDialog.modeProduction')}
              </label>
              <label className="convert-dialog__radio">
                <input type="radio" checked={mode === 'test'} onChange={() => setMode('test')} />
                {t('convertDialog.modeTest')}
              </label>
            </fieldset>

            <label className="convert-dialog__checkbox">
              <input
                type="checkbox"
                checked={skipProcessed}
                onChange={(event) => setSkipProcessed(event.target.checked)}
              />
              {t('convertDialog.skipProcessed')}
            </label>

            {hasWorkers && <ExecutionTargetSelect value={target} onChange={setTarget} />}
          </>
        )}

        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="convert-dialog__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={handleStart}
            disabled={starting || !profileId}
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
