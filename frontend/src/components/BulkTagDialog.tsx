import { Check, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api, tryApi } from '../api/client'
import { useTags } from '../context/TagsContext'
import type { Tag } from '../types/api'
import { TagBadge } from './TagBadge'
import './ConvertDialog.css'

interface BulkTagDialogProps {
  fileIds: string[]
  onClose: () => void
  onDone: () => void
}

type Mode = 'add' | 'replace'

// A tag chosen for the group: an existing one, or a name typed by hand (made
// an ad-hoc tag by the backend -- or, in the "My tags" block, a user-defined
// one -- never joining the AI vocabulary).
interface Pick {
  id?: string
  name: string
  color?: string
}

interface PickFieldProps {
  label: string
  placeholder: string
  options: Tag[]
  picks: Pick[]
  onChange: (picks: Pick[]) => void
  autoFocus?: boolean
}

// Type-or-pick control shared by the AI and the "My tags" blocks.
function PickField({ label, placeholder, options, picks, onChange, autoFocus }: PickFieldProps) {
  const { t } = useTranslation()
  const [text, setText] = useState('')
  const query = text.trim().toLowerCase()
  const suggestions = useMemo(() => {
    const chosen = new Set(picks.map((pick) => pick.id))
    return options
      .filter((tag) => !chosen.has(tag.id) && (!query || tag.display_name.toLowerCase().includes(query)))
      .slice(0, 12)
  }, [options, picks, query])

  function addTyped() {
    const name = text.trim()
    if (!name) {
      return
    }
    const existing = options.find((tag) => tag.display_name.toLowerCase() === name.toLowerCase())
    const duplicate = picks.some((pick) => (existing ? pick.id === existing.id : pick.name.toLowerCase() === name.toLowerCase()))
    if (!duplicate) {
      onChange([...picks, existing ? { id: existing.id, name: existing.display_name, color: existing.color } : { name }])
    }
    setText('')
  }

  return (
    <>
      <label className="convert-dialog__label">
        {label}
        <input
          type="text"
          className="convert-dialog__input"
          value={text}
          placeholder={placeholder}
          autoFocus={autoFocus}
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
              onRemove={() => onChange(picks.filter((candidate) => candidate !== pick))}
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
              onClick={() => onChange([...picks, { id: tag.id, name: tag.display_name, color: tag.color }])}
            />
          ))}
        </div>
      )}
    </>
  )
}

/**
 * Add tags to, or replace the tags of, every selected file, in two
 * independent blocks (user request): the AI tags block (add, or replace --
 * AI-assigned and manually typed tags are separate switches, so e.g. only the
 * AI guesses can be swapped for your own tags) and the "My tags" block for
 * the user-defined pool, with its own add / replace.
 */
export function BulkTagDialog({ fileIds, onClose, onDone }: BulkTagDialogProps) {
  const { t } = useTranslation()
  const { tags } = useTags()
  const [mode, setMode] = useState<Mode>('add')
  const [removeAi, setRemoveAi] = useState(true)
  const [removeManual, setRemoveManual] = useState(true)
  const [picks, setPicks] = useState<Pick[]>([])
  const [userMode, setUserMode] = useState<Mode>('add')
  const [userPicks, setUserPicks] = useState<Pick[]>([])
  const [userTags, setUserTags] = useState<Tag[]>([])
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEscapeClose(() => {
    if (!saving) {
      onClose()
    }
  })

  useEffect(() => {
    let cancelled = false
    void tryApi<{ tags: Tag[] }>('/api/tags?category=user').then((data) => {
      if (!cancelled) {
        setUserTags(data?.tags.filter((tag) => tag.is_active) ?? [])
      }
    })
    return () => {
      cancelled = true
    }
  }, [])

  const remove = mode === 'add' ? 'none' : removeAi && removeManual ? 'both' : removeAi ? 'ai' : removeManual ? 'manual' : 'none'
  const removeUserDefined = userMode === 'replace'
  const nothingToDo = picks.length === 0 && userPicks.length === 0 && remove === 'none' && !removeUserDefined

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
          add_user_tag_ids: userPicks.filter((pick) => pick.id).map((pick) => pick.id),
          add_user_names: userPicks.filter((pick) => !pick.id).map((pick) => pick.name),
          remove_user_defined: removeUserDefined,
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

        <PickField
          label={t('selection.tagsToAdd')}
          placeholder={t('selection.tagsPlaceholder')}
          options={tags}
          picks={picks}
          onChange={setPicks}
          autoFocus
        />

        <fieldset className="convert-dialog__fieldset">
          <legend>{t('selection.userTagsMode')}</legend>
          <label className="convert-dialog__radio">
            <input type="radio" name="bulk-user-tag-mode" checked={userMode === 'add'} onChange={() => setUserMode('add')} />
            {t('selection.userTagsModeAdd')}
          </label>
          <label className="convert-dialog__radio">
            <input
              type="radio"
              name="bulk-user-tag-mode"
              checked={userMode === 'replace'}
              onChange={() => setUserMode('replace')}
            />
            {t('selection.userTagsModeReplace')}
          </label>
        </fieldset>

        <PickField
          label={t('selection.userTagsToAdd')}
          placeholder={t('selection.userTagsPlaceholder')}
          options={userTags}
          picks={userPicks}
          onChange={setUserPicks}
        />

        {(remove !== 'none' || removeUserDefined) && (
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
