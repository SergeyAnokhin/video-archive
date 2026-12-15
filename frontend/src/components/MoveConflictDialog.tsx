import { Copy, Film, Replace, Trash2, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api, ApiError, tryApi } from '../api/client'
import type { FileEntry, FileMediaInfo } from '../types/api'
import { formatBitrate, formatDuration, formatSize } from '../utils/format'
import { fileCollageUrl } from '../utils/previewUrl'
import './ConvertDialog.css'
import './MoveConflictDialog.css'

/** The 409 `destination_collision` payload: what already sits at the destination. */
export interface MoveConflict {
  existingFileId: string | null
  existingSizeBytes: number | null
}

/** Returns the conflict a failed move reported, or null for any other error. */
export function getMoveConflict(err: unknown): MoveConflict | null {
  if (!(err instanceof ApiError) || err.code !== 'destination_collision') {
    return null
  }
  const error = (err.detail as { error?: { existing_file_id?: string | null; existing_size_bytes?: number | null } })
    .error
  return { existingFileId: error?.existing_file_id ?? null, existingSizeBytes: error?.existing_size_bytes ?? null }
}

type FileDetails = Pick<
  FileEntry,
  'id' | 'file_name' | 'size_bytes' | 'is_image_supported' | 'has_preview_asset' | 'is_video_supported'
> & { relative_path: string; preview_generated_at?: string | null }

interface MoveConflictDialogProps {
  /** The file being moved. */
  fileId: string
  targetDirectory: string
  conflict: MoveConflict
  /** The move went through (either way); the moved file is gone from its old place. */
  onResolved: () => void
  onCancel: () => void
}

export function MoveConflictDialog({ fileId, targetDirectory, conflict, onResolved, onCancel }: MoveConflictDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onCancel)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function resolve(onConflict: 'replace' | 'keep_existing' | 'keep_both') {
    setBusy(true)
    setError(null)
    try {
      await api(`/api/files/${fileId}/move`, {
        method: 'POST',
        body: { target_directory: targetDirectory, on_conflict: onConflict },
      })
      onResolved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  return createPortal(
    <div className="convert-dialog-overlay move-conflict__overlay" onClick={onCancel}>
      <div
        className="convert-dialog convert-dialog--wide"
        role="dialog"
        aria-modal="true"
        aria-label={t('library.moveConflictTitle')}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{t('library.moveConflictTitle')}</h2>
        <p className="convert-dialog__hint">
          {t('library.moveConflictHint', { path: targetDirectory || t('library.root') })}
        </p>

        <div className="move-conflict__columns">
          <ConflictFileCard heading={t('library.moveConflictSource')} fileId={fileId} />
          <ConflictFileCard
            heading={t('library.moveConflictExisting')}
            fileId={conflict.existingFileId}
            fallbackSizeBytes={conflict.existingSizeBytes}
          />
        </div>

        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="convert-dialog__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={() => void resolve('replace')}
            disabled={busy}
          >
            <Replace size={14} /> {t('library.moveConflictReplace')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={() => void resolve('keep_both')} disabled={busy}>
            <Copy size={14} /> {t('library.moveConflictKeepBoth')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={() => void resolve('keep_existing')} disabled={busy}>
            <Trash2 size={14} /> {t('library.moveConflictKeepExisting')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={onCancel} disabled={busy}>
            <X size={14} /> {t('convertDialog.cancel')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}

interface ConflictFileCardProps {
  heading: string
  /** Null: the file isn't in the library (exists on disk only), so only a size is known. */
  fileId: string | null
  fallbackSizeBytes?: number | null
}

function ConflictFileCard({ heading, fileId, fallbackSizeBytes = null }: ConflictFileCardProps) {
  const { t } = useTranslation()
  const [file, setFile] = useState<FileDetails | null>(null)
  const [media, setMedia] = useState<FileMediaInfo | null>(null)
  const [loading, setLoading] = useState(fileId !== null)

  useEffect(() => {
    if (fileId === null) {
      return
    }
    let cancelled = false
    // Media info may need a real probe on a cache miss, so it loads separately
    // and the card fills in as each part arrives.
    tryApi<FileDetails>(`/api/files/${fileId}`).then((json) => {
      if (!cancelled) {
        setFile(json)
      }
    })
    tryApi<FileMediaInfo>(`/api/files/${fileId}/media-info`)
      .then((json) => {
        if (!cancelled) {
          setMedia(json)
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
  }, [fileId])

  const na = t('library.mediaInfoUnavailable')
  const size = file?.size_bytes ?? fallbackSizeBytes
  const fields: { label: string; value: string }[] = [
    { label: t('library.mediaInfoSize'), value: size !== null ? formatSize(size) : na },
    {
      label: t('library.mediaInfoResolution'),
      value: media?.width && media.height ? `${media.width}×${media.height}` : na,
    },
    { label: t('library.mediaInfoCodec'), value: media?.video_codec?.toUpperCase() ?? na },
    { label: t('library.mediaInfoBitrate'), value: media?.bit_rate ? formatBitrate(media.bit_rate) : na },
    { label: t('library.mediaInfoDuration'), value: media?.duration ? formatDuration(media.duration) : na },
  ]

  let thumb = <Film size={40} />
  if (file?.is_image_supported) {
    thumb = <img src={`/api/files/${file.id}/stream`} alt="" className="move-conflict__thumb-img" />
  } else if (file?.is_video_supported && file.has_preview_asset) {
    thumb = <img src={fileCollageUrl(file)} alt="" className="move-conflict__thumb-img" />
  }

  return (
    <section className="move-conflict__card">
      <h3 className="move-conflict__heading">{heading}</h3>
      <div className="move-conflict__thumb">{thumb}</div>
      <p className="move-conflict__path" title={file?.relative_path}>
        {file?.relative_path ?? (fileId === null ? t('library.moveConflictNotInLibrary') : '…')}
      </p>
      <dl className={`move-conflict__fields ${loading ? 'move-conflict__fields--loading' : ''}`}>
        {fields.map((field) => (
          <div key={field.label} className="move-conflict__field">
            <dt>{field.label}</dt>
            <dd>{field.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}
