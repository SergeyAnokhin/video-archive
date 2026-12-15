import { Check, X } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api } from '../api/client'
import { useTags } from '../context/TagsContext'
import { TagBadge } from './TagBadge'
import './ConvertDialog.css'

interface BulkTagDialogProps {
  fileIds: string[]
  onClose: () => void
  onDone: () => void
}

type Mode = 'add' | 'replace'

// A tag chosen for the group: an existing one, or a name typed by hand (made
// an ad-hoc tag by the backend, never joining the AI vocabulary).
interface Pick {
  id?: string
  name: string
  color?: string
}

/**
 * Add tags to, or replace the tags of, every selected file. "Replace" removes
 * the chosen kinds first -- AI-assigned and manual tags are independent
 * switches, so e.g. only the AI guesses can be swapped for your own tags.
 * Variant-parameter tags are never removed.
 */
export function BulkTagDialog({ fileIds, onClose, onDone }: BulkTagDialogProps) {
  const { t } = useTranslation()
  const { tags } = useTags()
  const [mode, setMode] = useState<Mode>('add')
  const [removeAi, setRemoveAi] = useState(true)
  const [removeManual, setRemoveManual] = useState(true)
  const [picks, setPicks] = useState<Pick[]>([])
  const [text, setText] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEscapeClose(() => {
    if (!saving) {
      onClose()
    }
  })

  const query = text.trim().toLowerCase()
  const suggestions = useMemo(() => {
    const chosen = new Set(picks.map((pick) => pick.id))
    return tags
      .filter((tag) => !chosen.has(tag.id) && (!query || tag.display_name.toLowerCase().includes(query)))
      .slice(0, 12)
  }, [tags, picks, query])

  const remove = mode === 'add' ? 'none' : removeAi && removeManual ? 'both' : removeAi ? 'ai' : removeManual ? 'manual' : 'none'
  const nothingToDo = picks.length === 0 && remove === 'none'

  function addTyped() {
    const name = text.trim()
    if (!name) {
      return
    }
    const existing = tags.find((tag) => tag.display_name.toLowerCase() === name.toLowerCase())
    const duplicate = picks.some((pick) => (existing ? pick.id === existing.id : pick.name.toLowerCase() === name.toLowerCase()))
    if (!duplicate) {
      setPicks([...picks, existing ? { id: existing.id, name: existing.display_name, color: existing.color } : { name }])
    }
    setText('')
  }

  async function handleApply() {
    setSaving(true)
    setError(null)
    try {
      await api('/api/files/bulk-tags', {
        method: 'POST',
        body: {
          file_ids: fileIds,
          add_tag_ids: picks.filter((pick) => pick.id).map((pick) => pick.id),
          add_names: picks.filter((pick) => !pick.id).map((pick) => pick.name),
          remove,
        },
      })
      onDone()
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setSaving(false)
    }
  }

  return (
    <div className="convert-dialog-overlay" onClick={saving ? undefined : onClose}>
      <div
        className="convert-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('selection.tagsTitle', { count: fileIds.length })}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{t('selection.tagsTitle', { count: fileIds.length })}</h2>

        <fieldset className="convert-dialog__fieldset">
          <legend>{t('selection.tagsMode')}</legend>
          <label className="convert-dialog__radio">
            <input type="radio" name="bulk-tag-mode" checked={mode === 'add'} onChange={() => setMode('add')} />
            {t('selection.tagsModeAdd')}
          </label>
          <label className="convert-dialog__radio">
            <input type="radio" name="bulk-tag-mode" checked={mode === 'replace'} onChange={() => setMode('replace')} />
            {t('selection.tagsModeReplace')}
          </label>
          {mode === 'replace' && (
            <>
              <label className="convert-dialog__checkbox">
                <input type="checkbox" checked={removeAi} onChange={(event) => setRemoveAi(event.target.checked)} />
                {t('selection.tagsRemoveAi')}
              </label>
              <label className="convert-dialog__checkbox">
                <input type="checkbox" checked={removeManual} onChange={(event) => setRemoveManual(event.target.checked)} />
                {t('selection.tagsRemoveManual')}
              </label>
            </>
          )}
        </fieldset>

        <label className="convert-dialog__label">
          {t('selection.tagsToAdd')}
          <input
            type="text"
            className="convert-dialog__input"
            value={text}
            placeholder={t('selection.tagsPlaceholder')}
            autoFocus
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                addTyped()
              }
            }}
          />
        </label>

        {picks.length > 0 && (
          <div className="convert-dialog__hint">
            {picks.map((pick) => (
              <TagBadge
                key={pick.id ?? `new:${pick.name}`}
                displayName={pick.name}
                color={pick.color}
                onRemove={() => setPicks(picks.filter((candidate) => candidate !== pick))}
                removeLabel={t('library.tagsRemove', { name: pick.name })}
              />
            ))}
          </div>
        )}

        {suggestions.length > 0 && (
          <div className="convert-dialog__hint">
            {suggestions.map((tag) => (
              <TagBadge
                key={tag.id}
                displayName={tag.display_name}
                color={tag.color}
                onClick={() => setPicks([...picks, { id: tag.id, name: tag.display_name, color: tag.color }])}
              />
            ))}
          </div>
        )}

        {mode === 'replace' && remove !== 'none' && (
          <p className="convert-dialog__hint convert-dialog__hint--warning">
            {t('selection.tagsReplaceWarning', { count: fileIds.length })}
          </p>
        )}
        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="convert-dialog__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            disabled={saving || nothingToDo}
            onClick={() => void handleApply()}
          >
            <Check size={14} /> {t('selection.tagsApply')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={onClose} disabled={saving}>
            <X size={14} /> {t('convertDialog.cancel')}
          </button>
        </div>
      </div>
    </div>
  )
}
