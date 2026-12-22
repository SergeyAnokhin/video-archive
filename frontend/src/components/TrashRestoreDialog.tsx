import { Copy, Replace, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { api, ApiError, tryApi } from '../api/client'
import { useEscapeClose } from '../hooks/useEscapeClose'
import type { FileMediaInfo } from '../types/api'
import { formatBitrate, formatDuration, formatSize } from '../utils/format'
import { TunePreviewCompare, type TuneTileData } from './TunePreviewCompare'
import './ConvertDialog.css'
import './DuplicatesView.css'

export interface TrashRestoreItem {
  id: string
  original_relative_path: string
  file_name: string
  size_bytes: number | null
  is_video: boolean
  trashed_at: string
  reason?: string | null
  replaced_by_relative_path?: string | null
}

/** The 409 `destination_collision` payload of a restore: the file that is in the way. */
export interface RestoreConflict {
  existingFileId: string | null
  existingRelativePath: string
  existingSizeBytes: number | null
}

/** Returns the conflict a failed restore reported, or null for any other error. */
export function getRestoreConflict(err: unknown): RestoreConflict | null {
  if (!(err instanceof ApiError) || err.code !== 'destination_collision') {
    return null
  }
  const error = (
    err.detail as {
      error?: { existing_file_id?: string | null; existing_relative_path?: string; existing_size_bytes?: number | null }
    }
  ).error
  return {
    existingFileId: error?.existing_file_id ?? null,
    existingRelativePath: error?.existing_relative_path ?? '',
    existingSizeBytes: error?.existing_size_bytes ?? null,
  }
}

interface SideInfo {
  size_bytes: number | null
  width: number | null
  height: number | null
  video_codec: string | null
  bit_rate: number | null
  duration: number | null
}

function fromMediaInfo(media: FileMediaInfo | null, size: number | null): SideInfo {
  return {
    size_bytes: size,
    width: media?.width ?? null,
    height: media?.height ?? null,
    video_codec: media?.video_codec ?? null,
    bit_rate: media?.bit_rate ?? null,
    duration: media?.duration ?? null,
  }
}

interface TrashRestoreDialogProps {
  item: TrashRestoreItem
  conflict: RestoreConflict
  /** The restore went through (either way). */
  onResolved: () => void
  onCancel: () => void
}

/**
 * Restoring a trashed file onto one that is already there: both files side by
 * side in synced players (zoom/pan shared), with their size, resolution, codec
 * and bitrate, before choosing which one stays.
 */
export function TrashRestoreDialog({ item, conflict, onResolved, onCancel }: TrashRestoreDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onCancel)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [trashed, setTrashed] = useState<SideInfo>(fromMediaInfo(null, item.size_bytes))
  const [existing, setExisting] = useState<SideInfo>(fromMediaInfo(null, conflict.existingSizeBytes))

  useEffect(() => {
    let cancelled = false
    void tryApi<SideInfo>(`/api/trash/${item.id}/media-info`).then((json) => {
      if (json && !cancelled) setTrashed(json)
    })
    if (conflict.existingFileId) {
      void tryApi<FileMediaInfo>(`/api/files/${conflict.existingFileId}/media-info`).then((json) => {
        if (json && !cancelled) setExisting(fromMediaInfo(json, conflict.existingSizeBytes))
      })
    }
    return () => {
      cancelled = true
    }
  }, [item.id, conflict.existingFileId, conflict.existingSizeBytes])

  async function resolve(onConflict: 'replace' | 'keep_both') {
    setBusy(true)
    setError(null)
    try {
      await api(`/api/trash/${item.id}/restore`, { method: 'POST', body: { on_conflict: onConflict } })
      onResolved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  const trashedSrc = `/api/trash/${item.id}/stream`
  const existingSrc = conflict.existingFileId ? `/api/files/${conflict.existingFileId}/stream` : null
  const duration = Math.max(trashed.duration ?? 0, existing.duration ?? 0) || 10
  const ratio = trashed.size_bytes && existing.size_bytes ? existing.size_bytes / trashed.size_bytes : null

  const tiles: TuneTileData[] = [
    {
      key: 'trashed',
      title: t('trash.compareTrashed'),
      src: trashedSrc,
      offset: 0,
      state: 'ready',
      progress: null,
      message: null,
      sizeBytes: trashed.size_bytes,
      sizeIsEstimate: false,
      sizeRatio: null,
      encodeSeconds: null,
      workerName: null,
      isOriginal: true,
    },
  ]
  if (existingSrc) {
    tiles.push({
      key: 'existing',
      title: t('trash.compareExisting'),
      src: existingSrc,
      offset: 0,
      state: 'ready',
      progress: null,
      message: null,
      sizeBytes: existing.size_bytes,
      sizeIsEstimate: false,
      sizeRatio: ratio,
      encodeSeconds: null,
      workerName: null,
      isOriginal: false,
    })
  }

  return createPortal(
    <div
      className="duplicates-compare-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={t('trash.compareTitle')}
      tabIndex={-1}
      ref={(element) => element?.focus()}
    >
      <div className="duplicates-compare">
        <header className="duplicates-compare__header">
          <h3>{t('trash.compareTitle')}</h3>
          <button type="button" className="duplicates__icon-btn" aria-label={t('trash.close')} onClick={onCancel}>
            <X size={18} />
          </button>
        </header>
        <p className="convert-dialog__hint" style={{ margin: '0 var(--space-3)' }}>
          {t('trash.compareHint', { path: conflict.existingRelativePath || item.original_relative_path })}
          {item.reason === 'converted' ? ` ${t('trash.compareConvertedNote')}` : ''}
        </p>

        <div className="duplicates-compare__body">
          {item.is_video ? (
            <TunePreviewCompare tiles={tiles} duration={duration} maximized={false} onToggleMaximize={() => undefined} />
          ) : (
            <div className="duplicates-compare__images">
              <figure>
                <img src={trashedSrc} alt={t('trash.compareTrashed')} />
              </figure>
              {existingSrc && (
                <figure>
                  <img src={existingSrc} alt={t('trash.compareExisting')} />
                </figure>
              )}
            </div>
          )}
        </div>

        <div className="duplicates-compare__sides">
          <SideFacts heading={t('trash.compareTrashed')} path={item.original_relative_path} info={trashed} />
          <SideFacts
            heading={t('trash.compareExisting')}
            path={conflict.existingRelativePath}
            info={existing}
            ratio={ratio}
          />
        </div>

        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="duplicates-compare__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={() => void resolve('replace')}
            disabled={busy}
            title={t('trash.replaceHint')}
          >
            <Replace size={14} /> {t('trash.replace')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={() => void resolve('keep_both')} disabled={busy}>
            <Copy size={14} /> {t('trash.keepBoth')}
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

function SideFacts({ heading, path, info, ratio }: { heading: string; path: string; info: SideInfo; ratio?: number | null }) {
  const { t } = useTranslation()
  const na = t('library.mediaInfoUnavailable')
  const facts = [
    info.size_bytes !== null
      ? `${formatSize(info.size_bytes)}${ratio ? ` (${Math.round(ratio * 100)}%)` : ''}`
      : na,
    info.width && info.height ? `${info.width}×${info.height}` : na,
    info.video_codec ? info.video_codec.toUpperCase() : na,
    info.bit_rate ? formatBitrate(info.bit_rate) : na,
    info.duration ? formatDuration(info.duration) : na,
  ]
  return (
    <section className="duplicates-compare__side">
      <p className="duplicates__name" title={path}>
        <strong>{heading}</strong> · {path}
      </p>
      <p className="duplicates-compare__facts">{facts.join(' · ')}</p>
    </section>
  )
}
