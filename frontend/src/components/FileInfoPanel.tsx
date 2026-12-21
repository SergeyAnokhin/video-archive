import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import { useTranslation } from 'react-i18next'
import {
  ChevronLeft,
  ChevronRight,
  Copy,
  Film,
  FlaskConical,
  FolderInput,
  Images,
  PlayCircle,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Tags,
  Trash2,
  Wand2,
  X,
} from 'lucide-react'
import { formatBitrate, formatDuration, formatSize } from '../utils/format'
import { fileCollageUrl, refreshPreviewCache } from '../utils/previewUrl'
import { getRecentTags, recordRecentTag } from '../utils/recentTags'
import { buildTagSuggestions } from '../utils/tagSuggestions'
import { isTypingTarget, matchesHotkey, modalCount, withHotkey } from '../utils/hotkeys'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api, ApiError, tryApi } from '../api/client'
import type { ConversionMarker, FileEntry, FileMediaInfo, FileRefreshResponse, FileTagAssignment, Tag } from '../types/api'
import { FolderQuickActions } from './FolderQuickActions'
import { VariantTagChip } from './LibraryCards'
import { TagBadge } from './TagBadge'
import { UserDefinedTagButton } from './UserDefinedTagButton'
import './ConvertDialog.css'
import './FileInfoPanel.css'

interface FileInfoPanelProps {
  file: FileEntry
  previewing: boolean
  onClose: () => void
  onPreview: () => void
  onTag: () => void
  onTagTune?: () => void
  onConvert: () => void
  onTune: () => void
  onSimilar: () => void
  onDelete: () => void
  onMove: () => void
  onMoved?: () => void
  onOpenPlayback?: () => void
  onTagsChanged?: () => void
  onFileRefreshed?: (file: FileEntry) => void
  hasPrev?: boolean
  hasNext?: boolean
  onPrev?: () => void
  onNext?: () => void
}

const SPLIT_STORAGE_KEY = 'video-archive:file-info-split'
const SPLIT_MIN = 25
const SPLIT_MAX = 85
const SPLIT_DEFAULT = 70

function clampSplit(value: number): number {
  return Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, value))
}

function detectInitialSplit(): number {
  const stored = Number(window.localStorage.getItem(SPLIT_STORAGE_KEY))
  return Number.isFinite(stored) && stored > 0 ? clampSplit(stored) : SPLIT_DEFAULT
}

export function FileInfoPanel({
  file,
  previewing,
  onClose,
  onPreview,
  onTag,
  onTagTune,
  onConvert,
  onTune,
  onSimilar,
  onDelete,
  onMove,
  onMoved,
  onOpenPlayback,
  onTagsChanged,
  onFileRefreshed,
  hasPrev,
  hasNext,
  onPrev,
  onNext,
}: FileInfoPanelProps) {
  const { t } = useTranslation()
  const showThumbnail = file.is_video_supported && file.has_preview_asset
  const hasThumbImage = file.is_image_supported || showThumbnail
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const draggingRef = useRef(false)
  const [splitPercent, setSplitPercent] = useState<number>(() => detectInitialSplit())
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [mediaInfo, setMediaInfo] = useState<FileMediaInfo | null>(null)
  const [mediaInfoLoading, setMediaInfoLoading] = useState(true)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const [tags, setTags] = useState<FileTagAssignment[]>([])
  const [tagsLoading, setTagsLoading] = useState(true)
  const [tagInput, setTagInput] = useState('')
  const [addingTag, setAddingTag] = useState(false)
  const [tagError, setTagError] = useState<string | null>(null)
  const [tagOptions, setTagOptions] = useState<Tag[]>([])

  // Esc closes the full-size view first, then the panel itself.
  useEscapeClose(() => {
    if (lightboxOpen) {
      setLightboxOpen(false)
    } else {
      onClose()
    }
  })

  // Keyboard (user request, matches PlaybackModal/ImageViewerModal): arrows =
  // prev/next, Del = delete (still asks to confirm), F6 = move. Ignored while
  // focus is on the split-divider (its own ArrowLeft/ArrowRight resize the
  // panels, see handleDividerKeyDown) or a text field, and while a dialog
  // opened on top of the panel (move, convert, tag lab, ...) has the keyboard.
  // Re-registered on every render so the handlers below are never stale.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null
      if (target?.closest('.file-info-panel__divider') || isTypingTarget(target)) {
        return
      }
      if (modalCount() > (lightboxOpen ? 2 : 1)) {
        return
      }
      if (matchesHotkey(event, 'prev') && hasPrev && onPrev) {
        onPrev()
      } else if (matchesHotkey(event, 'next') && hasNext && onNext) {
        onNext()
      } else if (matchesHotkey(event, 'delete')) {
        handleDelete()
      } else if (matchesHotkey(event, 'move')) {
        event.preventDefault()
        onMove()
      } else if (matchesHotkey(event, 'open') && file.is_video_supported && onOpenPlayback) {
        // A focused button already reacts to Enter by itself.
        if (!target?.closest('button, a, [role="button"], summary')) {
          event.preventDefault()
          onOpenPlayback()
        }
      } else if (matchesHotkey(event, 'previewFile') && file.is_video_supported && !previewing) {
        onPreview()
      } else if (matchesHotkey(event, 'tags')) {
        onTag()
      } else if (matchesHotkey(event, 'convertFile') && file.is_video_supported) {
        onConvert()
      } else if (matchesHotkey(event, 'tuneFile') && (file.is_video_supported || file.is_image_supported)) {
        onTune()
      } else if (matchesHotkey(event, 'similar')) {
        onSimilar()
      }
    }
    // Capture phase for consistency with PlaybackModal/ImageViewerModal
    // (see the comment there); the target-based guards above work
    // identically in either phase.
    document.addEventListener('keydown', handleKeyDown, true)
    return () => document.removeEventListener('keydown', handleKeyDown, true)
  })

  const refreshTagOptions = useCallback(async () => {
    const data = await tryApi<{ tags: Tag[] }>('/api/tags/used?limit=1000&include_unused=true')
    if (data) {
      setTagOptions(data.tags)
    }
  }, [])

  useEffect(() => {
    void refreshTagOptions()
  }, [refreshTagOptions])

  // The folder the file lives in (the largest-files list shows files from all
  // over the source). Fetched on its own so it appears at once, not after a
  // possibly slow media probe.
  const [directoryPath, setDirectoryPath] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    setDirectoryPath(null)
    tryApi<{ directory_path: string }>(`/api/files/${file.id}`).then((data) => {
      if (!cancelled && data) {
        setDirectoryPath(data.directory_path)
      }
    })
    return () => {
      cancelled = true
    }
  }, [file.id])

  useEffect(() => {
    let cancelled = false
    setMediaInfo(null)
    setMediaInfoLoading(true)
    setRefreshError(null)
    tryApi<FileMediaInfo>(`/api/files/${file.id}/media-info`)
      .then((data) => {
        if (!cancelled) {
          setMediaInfo(data)
        }
      })
      .finally(() => {
        if (!cancelled) {
          setMediaInfoLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [file.id])

  // Manual refresh (user request): the initial fetch above is cache-first and
  // can be empty or stale -- a transient share hiccup, or a file converted on
  // disk whose DB row never got the conversion's update -- so this re-reads
  // the file from the source (size, fresh probe, inferred conversion status)
  // and hands the updated row up so the card's indicators follow.
  const refreshMediaInfo = useCallback(async () => {
    setMediaInfoLoading(true)
    setRefreshError(null)
    try {
      const data = await api<FileRefreshResponse>(`/api/files/${file.id}/refresh`, { method: 'POST' })
      setMediaInfo(data.media_info)
      refreshPreviewCache({ fileIds: [file.id] })
      onFileRefreshed?.({ ...file, ...data.file })
    } catch (err) {
      setRefreshError(
        t(err instanceof ApiError && err.code === 'file_missing_on_source' ? 'library.mediaInfoFileMissing' : 'library.mediaInfoRefreshError'),
      )
    } finally {
      setMediaInfoLoading(false)
    }
  }, [file, onFileRefreshed, t])

  useEffect(() => {
    let cancelled = false
    setTags([])
    setTagsLoading(true)
    tryApi<{ tags: FileTagAssignment[] }>(`/api/files/${file.id}/tags`)
      .then((data) => {
        if (!cancelled) {
          setTags(data?.tags ?? [])
        }
      })
      .finally(() => {
        if (!cancelled) {
          setTagsLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [file.id])

  const refetchTags = useCallback(async () => {
    setTagsLoading(true)
    try {
      const data = await tryApi<{ tags: FileTagAssignment[] }>(`/api/files/${file.id}/tags`)
      setTags(data?.tags ?? [])
    } finally {
      setTagsLoading(false)
    }
  }, [file.id])

  async function addTag(displayName: string) {
    const trimmed = displayName.trim()
    if (!trimmed) {
      return
    }
    setAddingTag(true)
    setTagError(null)
    try {
      await api(`/api/files/${file.id}/tags`, {
        method: 'POST',
        body: { display_name: trimmed },
      })
      recordRecentTag(trimmed)
      setTagInput('')
      await refetchTags()
      void refreshTagOptions()
      onTagsChanged?.()
    } catch {
      setTagError(t('library.tagsAddError'))
    } finally {
      setAddingTag(false)
    }
  }

  function handleAddTag(event: FormEvent) {
    event.preventDefault()
    void addTag(tagInput)
  }

  // Suggestion ordering (user request, shared with QuickTagAdd/TagLabModal):
  // tags recently added manually through a "+"-style control first, then the
  // rest of `tagOptions` (already usage-ordered) filtered to what's typed so
  // far -- `tagOptions` covers every pool and is fetched once at up to 500
  // entries, plenty to filter client-side rather than re-querying per
  // keystroke. Tags already on the file are left out (user request) so the
  // list shrinks as you pick and can't be clicked twice.
  const tagSuggestions = useMemo(() => {
    const query = tagInput.trim().toLowerCase()
    const chosen = new Set(tags.map((tag) => tag.tag_id))
    const available = tagOptions.filter((tag) => !chosen.has(tag.id))
    const filtered = query
      ? available.filter(
          (tag) => tag.tag_key.includes(query) || tag.display_name.toLowerCase().includes(query),
        )
      : available
    return buildTagSuggestions(getRecentTags(), filtered, query ? 50 : 10)
  }, [tagInput, tagOptions, tags])

  async function handleRemoveTag(tagId: string) {
    setTagError(null)
    try {
      await api(`/api/files/${file.id}/tags/${tagId}`, { method: 'DELETE' })
      setTags((current) => current.filter((tag) => tag.tag_id !== tagId))
      onTagsChanged?.()
    } catch {
      setTagError(t('library.tagsRemoveError'))
    }
  }

  const handleDividerPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault()
    const body = bodyRef.current
    if (!body) {
      return
    }
    draggingRef.current = true
    const rect = body.getBoundingClientRect()

    function handlePointerMove(moveEvent: PointerEvent) {
      if (!draggingRef.current) {
        return
      }
      const ratio = ((moveEvent.clientX - rect.left) / rect.width) * 100
      setSplitPercent(clampSplit(ratio))
    }

    function handlePointerUp() {
      draggingRef.current = false
      window.removeEventListener('pointermove', handlePointerMove)
      window.removeEventListener('pointerup', handlePointerUp)
      setSplitPercent((current) => {
        window.localStorage.setItem(SPLIT_STORAGE_KEY, String(current))
        return current
      })
    }

    window.addEventListener('pointermove', handlePointerMove)
    window.addEventListener('pointerup', handlePointerUp)
  }, [])

  function handleDividerKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    let delta = 0
    if (event.key === 'ArrowLeft') {
      delta = -2
    } else if (event.key === 'ArrowRight') {
      delta = 2
    } else {
      return
    }
    event.preventDefault()
    setSplitPercent((current) => {
      const next = clampSplit(current + delta)
      window.localStorage.setItem(SPLIT_STORAGE_KEY, String(next))
      return next
    })
  }

  const tagModels = Array.from(
    new Set(
      tags
        .filter((tag) => tag.provider_name !== 'manual' && tag.provider_name !== 'tuning')
        .map((tag) => tag.model_name ?? tag.provider_name)
        .filter((value): value is string => Boolean(value)),
    ),
  )

  const handleDelete = onDelete

  const na = t('library.mediaInfoUnavailable')

  // What the file's own conversion marker says (see `conversion_marker.py`):
  // shown only when the file carries one.
  function markerFields(marker: ConversionMarker | null): { label: string; value: string }[] {
    if (!marker) {
      return []
    }
    const fields: { label: string; value: string }[] = []
    let moment = ''
    if (marker.at) {
      const parsed = new Date(marker.at)
      moment = Number.isNaN(parsed.getTime()) ? marker.at : parsed.toLocaleString()
    }
    const status = marker.skipped
      ? t('library.markerSkipped', { saved: marker.saved_percent ?? '?', needed: marker.needed_percent ?? '?' })
      : marker.stamped
        ? t('library.markerStamped')
        : t('library.markerDone')
    fields.push({ label: t('library.mediaInfoConversion'), value: moment ? `${status} · ${moment}` : status })

    const encode = [
      marker.encoder ?? marker.codec,
      marker.crf != null ? `CRF ${marker.crf}` : null,
      marker.preset ? t('library.markerPreset', { preset: marker.preset }) : null,
    ].filter(Boolean)
    if (encode.length > 0) {
      fields.push({
        label: marker.skipped ? t('library.mediaInfoEncodeTried') : t('library.mediaInfoEncode'),
        value: encode.join(' · '),
      })
    }
    if (marker.audio) {
      fields.push({
        label: t('library.mediaInfoAudio'),
        value: marker.audio === 'drop' ? t('library.markerAudioDrop') : t('library.markerAudioCopy'),
      })
    }
    if (marker.max_dimension) {
      fields.push({ label: t('library.mediaInfoMaxDimension'), value: `${marker.max_dimension}px` })
    }
    if (marker.extra_args) {
      fields.push({ label: t('library.mediaInfoExtraArgs'), value: marker.extra_args })
    }
    return fields
  }
  const mediaFields: { label: string; value: string }[] = [
    { label: t('library.mediaInfoSize'), value: formatSize(file.size_bytes) },
    {
      label: t('library.mediaInfoResolution'),
      value: mediaInfo?.width && mediaInfo.height ? `${mediaInfo.width}×${mediaInfo.height}` : na,
    },
    { label: t('library.mediaInfoAspectRatio'), value: mediaInfo?.aspect_ratio ?? na },
    { label: t('library.mediaInfoCodec'), value: mediaInfo?.video_codec?.toUpperCase() ?? na },
    { label: t('library.mediaInfoBitrate'), value: mediaInfo?.bit_rate ? formatBitrate(mediaInfo.bit_rate) : na },
    { label: t('library.mediaInfoDuration'), value: mediaInfo?.duration ? formatDuration(mediaInfo.duration) : na },
    { label: t('library.mediaInfoFormat'), value: mediaInfo?.format_name ?? na },
    {
      label: t('library.mediaInfoProfile'),
      value: mediaInfo?.conversion_profile
        ? `${mediaInfo.conversion_profile.name} (${mediaInfo.conversion_profile.video_codec.toUpperCase()}, CRF ${mediaInfo.conversion_profile.crf})`
        : na,
    },
    ...markerFields(mediaInfo?.conversion_marker ?? null),
  ]

  return (
    <div className="convert-dialog-overlay" onClick={onClose}>
      <div
        className="convert-dialog file-info-panel"
        role="dialog"
        aria-modal="true"
        aria-label={file.file_name}
        onClick={(event) => event.stopPropagation()}
      >
        <button
          type="button"
          className="file-info-panel__close"
          aria-label={t('playbackModal.close')}
          title={withHotkey(t('hint.close'), 'close')}
          onClick={onClose}
        >
          <X size={20} />
        </button>

        {onMoved && (
          <div className="file-info-panel__folder-actions">
            <FolderQuickActions fileId={file.id} onMoved={onMoved} />
          </div>
        )}

        {(hasPrev || hasNext) && (
          <div className="file-info-panel__nav-group">
            <button
              type="button"
              className="file-info-panel__nav"
              aria-label={t('playbackModal.previous')}
              title={withHotkey(t('hint.prevItem'), 'prev')}
              onClick={onPrev}
              disabled={!hasPrev || !onPrev}
            >
              <ChevronLeft size={16} />
            </button>
            <button
              type="button"
              className="file-info-panel__nav"
              aria-label={t('playbackModal.next')}
              title={withHotkey(t('hint.nextItem'), 'next')}
              onClick={onNext}
              disabled={!hasNext || !onNext}
            >
              <ChevronRight size={16} />
            </button>
          </div>
        )}

        <h2 className="convert-dialog__title">{file.file_name}</h2>

        <div
          className="file-info-panel__body"
          ref={bodyRef}
          style={{ '--fip-split': `${splitPercent}%` } as CSSProperties}
        >
          {hasThumbImage ? (
            <button
              type="button"
              className="file-info-panel__thumb file-info-panel__thumb--clickable"
              aria-label={t('library.viewFullSize')}
              title={t('library.viewFullSize')}
              onClick={() => setLightboxOpen(true)}
            >
              {file.is_image_supported ? (
                <img src={`/api/files/${file.id}/stream`} alt="" className="file-info-panel__thumb-img" />
              ) : (
                <img src={fileCollageUrl(file)} alt="" className="file-info-panel__thumb-img" />
              )}
            </button>
          ) : (
            <div className="file-info-panel__thumb">
              <Film size={40} />
            </div>
          )}

          <div
            className="file-info-panel__divider"
            role="separator"
            aria-orientation="vertical"
            aria-label={t('library.resizePanels')}
            title={t('library.resizePanels')}
            tabIndex={0}
            onPointerDown={handleDividerPointerDown}
            onKeyDown={handleDividerKeyDown}
          />

          <div className="file-info-panel__details">
            <ul className="file-info-panel__status">
              <li className="file-info-panel__status-item">
                <span
                  className={`file-info-panel__dot ${
                    file.converted_at ? 'file-info-panel__dot--done' : 'file-info-panel__dot--conversion'
                  }`}
                />
                {t(file.converted_at ? 'library.statusConvertedYes' : 'library.statusConvertedNo')}
              </li>
              <li className="file-info-panel__status-item">
                <span
                  className={`file-info-panel__dot ${
                    file.has_preview_asset ? 'file-info-panel__dot--done' : 'file-info-panel__dot--preview'
                  }`}
                />
                {t(file.has_preview_asset ? 'library.statusPreviewYes' : 'library.statusPreviewNo')}
              </li>
              <li className="file-info-panel__status-item">
                <span
                  className={`file-info-panel__dot ${
                    file.tagged_at ? 'file-info-panel__dot--done' : 'file-info-panel__dot--tag'
                  }`}
                />
                {t(file.tagged_at ? 'library.statusTaggedYes' : 'library.statusTaggedNo')}
              </li>
              {file.is_variant && (
                <li className="file-info-panel__status-item">
                  <span className="file-info-panel__dot file-info-panel__dot--done" />
                  {t('indicators.fileIsVariant')}
                </li>
              )}
              {file.is_original && (
                <li className="file-info-panel__status-item">
                  <span className="file-info-panel__dot file-info-panel__dot--done" />
                  {t('indicators.fileIsOriginal')}
                </li>
              )}
            </ul>

            {file.is_variant && file.variant_tags && file.variant_tags.length > 0 && (
              <div className="file-info-panel__tags-section">
                <h3 className="file-info-panel__tags-title">{t('library.tuningSectionTitle')}</h3>
                <div className="file-info-panel__variant-tags">
                  {file.variant_tags.map((tag, index) => (
                    <VariantTagChip key={index} tag={tag} />
                  ))}
                </div>
              </div>
            )}

            <div className="file-info-panel__tags-section">
              <h3 className="file-info-panel__tags-title">{t('library.tagsSectionTitle')}</h3>
              {!tagsLoading && tags.length === 0 && (
                <p className="file-info-panel__tags-empty">{t('library.tagsEmpty')}</p>
              )}
              {tags.length > 0 && (
                <>
                  <ul className="file-info-panel__tags-list">
                    {tags.map((tag) => (
                      <li key={tag.tag_id} className="file-info-panel__tags-row">
                        <TagBadge
                          displayName={tag.display_name}
                          color={tag.color}
                          scoreLabel={`${tag.score}%`}
                          title={
                            tag.provider_name === 'manual'
                              ? t('library.tagsManualLabel')
                              : tag.provider_name === 'tuning'
                                ? t('library.tagsTuningLabel')
                                : undefined
                          }
                          onRemove={() => handleRemoveTag(tag.tag_id)}
                          removeLabel={t('library.tagsRemove', { name: tag.display_name })}
                        />
                      </li>
                    ))}
                  </ul>
                  {tagModels.length > 0 && (
                    <p className="file-info-panel__tags-model">
                      {t('library.tagsModelLabel', { model: tagModels.join(', ') })}
                    </p>
                  )}
                </>
              )}
              <div className="file-info-panel__tags-add-wrap">
                <form className="file-info-panel__tags-add" onSubmit={handleAddTag}>
                  <input
                    type="text"
                    className="file-info-panel__tags-input"
                    placeholder={t('library.tagsAddPlaceholder')}
                    value={tagInput}
                    onChange={(event) => setTagInput(event.target.value)}
                  />
                  <button
                    type="submit"
                    className="file-info-panel__tags-add-btn"
                    disabled={!tagInput.trim() || addingTag}
                    aria-label={t('library.tagsAddButton')}
                    title={t('library.tagsAddButton')}
                  >
                    <Plus size={14} />
                  </button>
                </form>
                {tagSuggestions.length > 0 && (
                  <div className="file-info-panel__tags-suggestions">
                    {tagSuggestions.map((option) => (
                      <TagBadge
                        key={option.id}
                        displayName={option.display_name}
                        color={option.color}
                        onClick={addingTag ? undefined : () => void addTag(option.display_name)}
                      />
                    ))}
                  </div>
                )}
              </div>
              {tagError && <p className="file-info-panel__tags-error">{tagError}</p>}
              <UserDefinedTagButton
                fileId={file.id}
                variant="panel"
                onTagAdded={() => {
                  void refetchTags()
                  onTagsChanged?.()
                }}
              />
            </div>

            <div className="file-info-panel__media-header">
              <h3 className="file-info-panel__tags-title">{t('library.mediaInfoSectionTitle')}</h3>
              <button
                type="button"
                className="file-info-panel__media-refresh"
                aria-label={t('library.mediaInfoRefresh')}
                title={t('library.mediaInfoRefresh')}
                onClick={() => void refreshMediaInfo()}
                disabled={mediaInfoLoading}
              >
                <RefreshCw size={13} className={mediaInfoLoading ? 'file-info-panel__media-refresh-icon--spinning' : undefined} />
              </button>
            </div>
            {mediaInfo?.probe_failed && !mediaInfoLoading && !refreshError && (
              <p className="file-info-panel__media-warning">{t('library.mediaInfoProbeFailed')}</p>
            )}
            {refreshError && !mediaInfoLoading && <p className="file-info-panel__media-warning">{refreshError}</p>}
            {directoryPath !== null && (
              <dl className="file-info-panel__location">
                <div className="file-info-panel__media-field">
                  <dt>{t('library.mediaInfoLocation')}</dt>
                  <dd title={directoryPath}>/{directoryPath}</dd>
                </div>
              </dl>
            )}
            <dl className={`file-info-panel__media-grid ${mediaInfoLoading ? 'file-info-panel__media-grid--loading' : ''}`}>
              {mediaFields.map((field) => (
                <div key={field.label} className="file-info-panel__media-field">
                  <dt>{field.label}</dt>
                  <dd>{field.value}</dd>
                </div>
              ))}
            </dl>
          </div>
        </div>

        <div className="convert-dialog__actions">
          {file.is_video_supported && onOpenPlayback && (
            <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.playFile'), 'open')} onClick={onOpenPlayback}>
              <PlayCircle size={14} /> {t('library.playFile')}
            </button>
          )}
          {file.is_video_supported && (
            <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.previewFile'), 'previewFile')} onClick={onPreview} disabled={previewing}>
              <Images size={14} /> {t('library.previewFile')}
            </button>
          )}
          <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.tagFile'), 'tags')} onClick={onTag}>
            <Tags size={14} /> {t('library.tagFile')}
          </button>
          {onTagTune && (file.is_video_supported || file.is_image_supported) && (
            <button type="button" className="convert-dialog__button" title={t('hint.tagTuneFile')} onClick={onTagTune}>
              <FlaskConical size={14} /> {t('library.tagTuneFile')}
            </button>
          )}
          {file.is_video_supported && (
            <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.convertFile'), 'convertFile')} onClick={onConvert}>
              <Wand2 size={14} /> {t('library.convertFile')}
            </button>
          )}
          {(file.is_video_supported || file.is_image_supported) && (
            <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.tuneFile'), 'tuneFile')} onClick={onTune}>
              <SlidersHorizontal size={14} /> {t('library.tuneFile')}
            </button>
          )}
          <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.similar'), 'similar')} onClick={onSimilar}>
            <Copy size={14} /> {t('library.similar')}
          </button>
          <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.moveFile'), 'move')} onClick={onMove}>
            <FolderInput size={14} /> {t('library.moveFile')}
          </button>
          <button type="button" className="convert-dialog__button" title={withHotkey(t('hint.deleteFile'), 'delete')} onClick={handleDelete}>
            <Trash2 size={14} /> {t('library.deleteFile')}
          </button>
        </div>
      </div>

      {lightboxOpen && hasThumbImage && (
        <div
          className="file-info-panel__lightbox-overlay"
          role="dialog"
          aria-modal="true"
          aria-label={file.file_name}
          onClick={(event) => {
            event.stopPropagation()
            setLightboxOpen(false)
          }}
        >
          <div className="file-info-panel__lightbox-actions" onClick={(event) => event.stopPropagation()}>
            <button
              type="button"
              className="file-info-panel__lightbox-delete"
              aria-label={t('library.deleteFile')}
              title={withHotkey(t('hint.deleteFile'), 'delete')}
              onClick={handleDelete}
            >
              <Trash2 size={18} />
            </button>
            <button
              type="button"
              className="file-info-panel__lightbox-close"
              aria-label={t('playbackModal.close')}
              title={withHotkey(t('hint.close'), 'close')}
              onClick={() => setLightboxOpen(false)}
            >
              <X size={20} />
            </button>
          </div>
          <img
            src={file.is_image_supported ? `/api/files/${file.id}/stream` : fileCollageUrl(file)}
            alt=""
            className="file-info-panel__lightbox-img"
            onClick={(event) => event.stopPropagation()}
          />
        </div>
      )}
    </div>
  )
}
