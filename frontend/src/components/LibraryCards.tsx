import { useTranslation } from 'react-i18next'
import { Archive, Check, CheckCircle2, Clock, File as FileIcon, Film, Folder, Image as ImageIcon, Info, Loader2, SlidersHorizontal, Star, Trash2, Wand2 } from 'lucide-react'
import type { DirectoryEntry, FileEntry, VariantTag } from '../types/api'
import { formatDuration, formatSize } from '../utils/format'
import type { ConvertState } from '../utils/largestFiles'
import { useRetryingImage } from '../hooks/useRetryingImage'
import { withHotkey } from '../utils/hotkeys'
import { fileCollageUrl, fileGifUrl, fileThumbUrl, folderGifUrl } from '../utils/previewUrl'
import { TagBadge } from './TagBadge'
import './LibraryView.css'

function variantTagOverlayText(tag: VariantTag): string {
  switch (tag.param) {
    case 'dimension':
      return `${tag.value}px`
    case 'crf':
      return `CRF ${tag.value}`
    case 'codec':
      return String(tag.value).toUpperCase()
  }
}

function useVariantTagLabel(tag: VariantTag): string {
  const { t } = useTranslation()
  const key =
    tag.param === 'dimension' ? 'indicators.variantTagDimension' : tag.param === 'crf' ? 'indicators.variantTagCrf' : 'indicators.variantTagCodec'
  return t(key, { value: tag.param === 'codec' ? String(tag.value).toUpperCase() : tag.value })
}

export function FolderCard({
  dir,
  onOpen,
  onToggleFavorite,
  onDelete,
  cursor = false,
  selected = false,
  selectionActive = false,
  onToggleSelect,
  onSelectRange,
}: {
  dir: DirectoryEntry
  onOpen: () => void
  onToggleFavorite: () => void
  onDelete: () => void
  /** The keyboard cursor sits on this card. */
  cursor?: boolean
  /** Multi-select (library grid only), same behaviour as on file cards. */
  selected?: boolean
  selectionActive?: boolean
  onToggleSelect?: () => void
  onSelectRange?: () => void
}) {
  const { t } = useTranslation()
  const status = dir.status
  const showConversionDot = Boolean(status && !status.conversion_complete)
  const showPreviewDot = Boolean(status && !status.preview_complete)
  const showThumbnail = dir.has_folder_preview
  const folderGif = useRetryingImage(folderGifUrl(dir))
  const hasBody = Boolean(status || (dir.top_tags && dir.top_tags.length > 0))

  return (
    <div
      className={`library-card library-card--folder${selected ? ' library-card--selected' : ''}${cursor ? ' library-card--cursor' : ''}`}
      data-nav-key={`dir:${dir.path}`}
      role="button"
      tabIndex={0}
      onClick={(event) => {
        // Ctrl+click toggles, Shift+click selects a range; a plain click opens.
        if (onToggleSelect && (event.ctrlKey || event.metaKey)) {
          onToggleSelect()
        } else if (onSelectRange && event.shiftKey) {
          onSelectRange()
        } else {
          onOpen()
        }
      }}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onOpen()
        }
      }}
    >
      <div className="library-card__thumb-frame" title={dir.name}>
        <div className="library-card__thumb">
          {showThumbnail ? (
            <img
              src={folderGif.src}
              alt=""
              className="library-card__thumb-img"
              loading="lazy"
              onError={folderGif.onError}
            />
          ) : (
            <Folder size={28} />
          )}
        </div>
        {onToggleSelect && (
          <button
            type="button"
            className={`library-card__select-btn library-card__select-btn--folder${selected ? ' library-card__select-btn--on' : ''}${selectionActive ? ' library-card__select-btn--visible' : ''}`}
            role="checkbox"
            aria-checked={selected}
            aria-label={t('selection.selectFolder')}
            title={withHotkey(t('hint.selectFolder'), 'selectToggle')}
            onClick={(event) => {
              event.stopPropagation()
              if (onSelectRange && event.shiftKey) {
                onSelectRange()
              } else {
                onToggleSelect()
              }
            }}
          >
            {selected && <Check size={14} />}
          </button>
        )}
        <button
          type="button"
          className={`library-card__favorite-btn ${dir.is_favorite ? 'library-card__favorite-btn--active' : ''}`}
          aria-label={t(dir.is_favorite ? 'library.unfavoriteFolder' : 'library.favoriteFolder')}
          title={t(dir.is_favorite ? 'library.unfavoriteFolder' : 'library.favoriteFolder')}
          onClick={(event) => {
            event.stopPropagation()
            onToggleFavorite()
          }}
        >
          <Star size={16} fill={dir.is_favorite ? 'currentColor' : 'none'} />
        </button>
        <button
          type="button"
          className="library-card__folder-delete-btn"
          aria-label={t('library.deleteFolder')}
          title={t('library.deleteFolder')}
          onClick={(event) => {
            event.stopPropagation()
            if (window.confirm(t('library.confirmDeleteFolder', { name: dir.name }))) {
              onDelete()
            }
          }}
        >
          <Trash2 size={14} />
        </button>
        {(showConversionDot || showPreviewDot) && (
          <div className="library-card__badges">
            {showConversionDot && (
              <span
                className="library-card__dot library-card__dot--conversion"
                title={t('indicators.conversionIncomplete', {
                  converted: status?.converted_count,
                  total: status?.total_supported_files,
                })}
              />
            )}
            {showPreviewDot && (
              <span
                className="library-card__dot library-card__dot--preview"
                title={t('indicators.previewIncomplete', {
                  generated: status?.preview_count,
                  total: status?.total_supported_files,
                })}
              />
            )}
          </div>
        )}
        <div className="library-card__folder-label">
          <span className="library-card__folder-label-text">{dir.name}</span>
        </div>
      </div>
      {hasBody && (
        <div className="library-card__body">
          {status && (
            <div className="library-card__meta">
              {t('library.folderFileCount', { count: status.total_supported_files })} • {formatSize(status.total_size_bytes)}
            </div>
          )}
          {status && status.top_variant_tags.length > 0 && (
            <div className="library-card__tag-row">
              {status.top_variant_tags.map((tag, index) => (
                <VariantTagChip key={index} tag={tag} />
              ))}
            </div>
          )}
          {dir.top_tags && dir.top_tags.length > 0 && (
            <div className="library-card__tag-row">
              {dir.top_tags.map((tag) => (
                <TagBadge
                  key={tag.tag_id}
                  displayName={tag.display_name}
                  color={tag.color}
                  title={`${tag.display_name} (${tag.usage_count})`}
                />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

interface FileCardProps {
  file: FileEntry
  onPlay: () => void
  onInfo: () => void
  onDelete: () => void
  /** Offered only where passed (largest-files list): opens this file's own convert dialog. */
  onConvert?: () => void
  /** Multi-select (library grid only): omitted where selection is not offered. */
  selected?: boolean
  /** Something is selected, so the checkbox stays visible on every card. */
  selectionActive?: boolean
  /** The keyboard cursor sits on this card. */
  cursor?: boolean
  onToggleSelect?: () => void
  onSelectRange?: () => void
  /** A convert job is encoding this file now, or still has it waiting. */
  converting?: ConvertState
  /** A conversion result kept on screen (largest-files list) for checking its quality. */
  convertedCheck?: boolean
}

export function FileCard({
  file,
  onPlay,
  onInfo,
  onDelete,
  onConvert,
  selected = false,
  selectionActive = false,
  cursor = false,
  onToggleSelect,
  onSelectRange,
  converting,
  convertedCheck,
}: FileCardProps) {
  const { t } = useTranslation()
  // Each thumbnail source retries on its own before the card falls back to the
  // next one (GIF -> static collage -> icon); see `useRetryingImage`.
  const gif = useRetryingImage(fileGifUrl(file))
  const collage = useRetryingImage(fileCollageUrl(file))
  // Small cached thumbnail first; the whole original only if that fails.
  const imageThumb = useRetryingImage(fileThumbUrl(file))
  const image = useRetryingImage(`/api/files/${file.id}/stream`)
  const thumb = gif.failed ? collage : gif
  const showConversionDot = file.is_video_supported && !file.converted_at
  const showPreviewDot = file.is_video_supported && !file.has_preview_asset
  const showThumbnail = file.is_video_supported && file.has_preview_asset

  return (
    <div
      className={`library-card${selected ? ' library-card--selected' : ''}${cursor ? ' library-card--cursor' : ''}${converting ? ' library-card--converting' : ''}`}
      data-nav-key={`file:${file.id}`}
    >
      <div className="library-card__thumb-frame">
        <button
          type="button"
          className="library-card__thumb"
          aria-label={t('library.play')}
          title={t('library.play')}
          onClick={(event) => {
            // Ctrl+click toggles, Shift+click selects a range (as in Explorer
            // and Total Commander); a plain click still plays.
            if (onToggleSelect && (event.ctrlKey || event.metaKey)) {
              onToggleSelect()
            } else if (onSelectRange && event.shiftKey) {
              onSelectRange()
            } else {
              onPlay()
            }
          }}
        >
          {file.is_image_supported && !imageThumb.failed ? (
            <img
              src={imageThumb.src}
              alt=""
              className="library-card__thumb-img"
              loading="lazy"
              onError={imageThumb.onError}
            />
          ) : file.is_image_supported && !image.failed ? (
            <img
              src={image.src}
              alt=""
              className="library-card__thumb-img"
              loading="lazy"
              onError={image.onError}
            />
          ) : showThumbnail && !(gif.failed && collage.failed) ? (
            <img
              src={thumb.src}
              alt=""
              className="library-card__thumb-img"
              loading="lazy"
              onError={thumb.onError}
            />
          ) : file.is_video_supported ? (
            <Film size={28} />
          ) : file.is_image_supported ? (
            <ImageIcon size={28} />
          ) : (
            <FileIcon size={28} />
          )}
          {file.variant_tags && file.variant_tags.length > 0 && (
            <span className="library-card__variant-overlay">
              {file.variant_tags.map(variantTagOverlayText).join(' · ')}
            </span>
          )}
        </button>
        {convertedCheck && !converting && (
          <span className="library-card__converted-check" title={t('indicators.fileJustConverted')}>
            <CheckCircle2 size={20} />
          </span>
        )}
        {converting && (
          <span
            className="library-card__converting"
            role="status"
            title={t(converting === 'running' ? 'indicators.fileConverting' : 'indicators.fileConvertQueued')}
          >
            {converting === 'running' ? (
              <Loader2 size={28} className="library-view__icon-spin" />
            ) : (
              <Clock size={28} />
            )}
          </span>
        )}
        {onToggleSelect && (
          <button
            type="button"
            className={`library-card__select-btn${selected ? ' library-card__select-btn--on' : ''}${selectionActive ? ' library-card__select-btn--visible' : ''}`}
            role="checkbox"
            aria-checked={selected}
            aria-label={t('selection.select')}
            title={withHotkey(t('hint.selectFile'), 'selectToggle')}
            onClick={(event) => {
              // Shift+click on the checkbox selects a range too, like on the thumbnail.
              if (onSelectRange && event.shiftKey) {
                onSelectRange()
              } else {
                onToggleSelect()
              }
            }}
          >
            {selected && <Check size={14} />}
          </button>
        )}
        <button
          type="button"
          className="library-card__info-btn"
          aria-label={t('library.info')}
          title={t('library.info')}
          onClick={onInfo}
        >
          <Info size={16} />
        </button>
        {file.duration_seconds != null && (
          <span className="library-card__duration-badge">{formatDuration(file.duration_seconds)}</span>
        )}
        {(showConversionDot || showPreviewDot || file.is_variant || file.is_original) && (
          <div className="library-card__badges">
            {showConversionDot && (
              <span
                className="library-card__dot library-card__dot--conversion"
                title={t('indicators.fileNotConverted')}
              />
            )}
            {showPreviewDot && (
              <span
                className="library-card__dot library-card__dot--preview"
                title={t('indicators.fileNoPreview')}
              />
            )}
            {file.is_variant && (
              <span
                className="library-card__marker library-card__marker--variant"
                title={t('indicators.fileIsVariant')}
              >
                <SlidersHorizontal size={14} />
              </span>
            )}
            {file.is_original && (
              <span
                className="library-card__marker library-card__marker--original"
                title={t('indicators.fileIsOriginal')}
              >
                <Archive size={14} />
              </span>
            )}
          </div>
        )}
      </div>
      <div className="library-card__body">
        <div className="library-card__name" title={file.file_name}>
          {file.file_name}
        </div>
        <div className="library-card__meta">
          <span className="library-card__meta-size">
            {formatSize(file.size_bytes)}
            {onConvert && file.is_video_supported && !converting && (
              <button
                type="button"
                className="library-card__convert-btn"
                aria-label={t('library.convertFile')}
                title={t('library.convertFile')}
                onClick={(event) => {
                  event.stopPropagation()
                  onConvert()
                }}
              >
                <Wand2 size={14} />
              </button>
            )}
            <button
              type="button"
              className="library-card__delete-btn"
              aria-label={t('library.deleteFile')}
              title={t('library.deleteFile')}
              onClick={(event) => {
                event.stopPropagation()
                onDelete()
              }}
            >
              <Trash2 size={14} />
            </button>
          </span>
        </div>
        {file.ai_tags && file.ai_tags.length > 0 && (
          <div className="library-card__tag-row">
            {file.ai_tags.map((tag) => (
              <TagBadge
                key={tag.tag_id}
                displayName={tag.display_name}
                color={tag.color}
                title={[`${tag.score}%`, tag.model_name ?? tag.provider_name].filter(Boolean).join(' · ')}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

export function VariantTagChip({ tag }: { tag: VariantTag }) {
  const label = useVariantTagLabel(tag)
  return <span className="library-card__tag">{label}</span>
}
