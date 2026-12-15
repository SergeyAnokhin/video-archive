import { Bot, FolderInput, Tags, Trash2, Wand2, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { withHotkey } from '../utils/hotkeys'
import './LibraryView.css'
import './ConvertDialog.css'

interface SelectionBarProps {
  fileCount: number
  folderCount: number
  busy: boolean
  /** Progress or result of the last group action. */
  status: { text: string; error?: boolean } | null
  /** Some selected file is a video or a folder is selected, so converting makes sense. */
  canConvert: boolean
  onTags: () => void
  onAiTags: () => void
  onConvert: () => void
  onMove: () => void
  onDelete: () => void
  onClear: () => void
}

/** Group actions for the files selected in the library grid. */
export function SelectionBar({
  fileCount,
  folderCount,
  busy,
  status,
  canConvert,
  onTags,
  onAiTags,
  onConvert,
  onMove,
  onDelete,
  onClear,
}: SelectionBarProps) {
  const { t } = useTranslation()
  return (
    <div className="selection-bar" role="toolbar" aria-label={t('selection.toolbar')}>
      <span className="selection-bar__count">
        {folderCount > 0
          ? t('selection.countMixed', { files: fileCount, folders: folderCount })
          : t('selection.count', { count: fileCount })}
      </span>
      {fileCount > 0 && (
        <button
          type="button"
          className="convert-dialog__button"
          title={withHotkey(t('hint.selectionTags'), 'tags')}
          disabled={busy}
          onClick={onTags}
        >
          <Tags size={14} /> {t('selection.tags')}
        </button>
      )}
      <button
        type="button"
        className="convert-dialog__button"
        title={withHotkey(t('hint.selectionAiTags'), 'aiTags')}
        disabled={busy}
        onClick={onAiTags}
      >
        <Bot size={14} /> {t('selection.aiTags')}
      </button>
      {canConvert && (
        <button
          type="button"
          className="convert-dialog__button"
          title={withHotkey(t('hint.selectionConvert'), 'convertFile')}
          disabled={busy}
          onClick={onConvert}
        >
          <Wand2 size={14} /> {t('selection.convert')}
        </button>
      )}
      {fileCount > 0 && (
        <button
          type="button"
          className="convert-dialog__button"
          title={withHotkey(t('hint.selectionMove'), 'move')}
          disabled={busy}
          onClick={onMove}
        >
          <FolderInput size={14} /> {t('selection.move')}
        </button>
      )}
      <button
        type="button"
        className="convert-dialog__button"
        title={withHotkey(t('hint.selectionDelete'), 'delete')}
        disabled={busy}
        onClick={onDelete}
      >
        <Trash2 size={14} /> {t('selection.delete')}
      </button>
      <button
        type="button"
        className="convert-dialog__button convert-dialog__button--icon"
        aria-label={t('selection.clear')}
        title={withHotkey(t('hint.selectionClear'), 'close')}
        onClick={onClear}
      >
        <X size={14} />
      </button>
      {status && (
        <p className={`selection-bar__status${status.error ? ' selection-bar__status--error' : ''}`}>{status.text}</p>
      )}
    </div>
  )
}
