import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Bot, Loader2, Tag as TagIcon, X } from 'lucide-react'
import { getRecentTags, recordRecentTag } from '../utils/recentTags'
import { buildTagSuggestions } from '../utils/tagSuggestions'
import { useExclusiveMenu } from '../hooks/useExclusiveMenu'
import { HOTKEYS, hasPrimaryKeyboard, isTypingTarget, matchesHotkey, withHotkey } from '../utils/hotkeys'
import { api } from '../api/client'
import { useFileTags } from '../hooks/useFileTags'
import { useQuickTag } from '../hooks/useQuickTag'
import type { Tag } from '../types/api'
import { FileTagChips } from './FileTagChips'
import { TagBadge } from './TagBadge'
import './QuickTagAdd.css'

interface QuickTagAddProps {
  fileId: string
  onTagAdded?: () => void
  // Controlled open state (user report: opening this while UserDefinedTagButton
  // was already open left both popovers stacked on screen at once). Optional
  // -- omitted, this falls back to managing its own open/closed state, so a
  // caller that doesn't need cross-popover coordination doesn't have to wire
  // anything up.
  open?: boolean
  onOpenChange?: (open: boolean) => void
}

// Compact inline tag control meant to sit directly over the playback
// screen's video (user request): no modal, a transparent button that toggles
// a popover. The popover shows what is on the file right now (every tag but
// the user-defined ones, which have their own button) with a remove button on
// each, a one-tap "tag with AI" action that runs in the background -- a dot on
// the button tells when it is working and when new tags are waiting -- and
// the add field. Suggestions (user request) put the 10 tags most recently
// added manually through a "+"-style control first (`recentTags.ts`, shared
// across QuickTagAdd/FileInfoPanel/TagLabModal), then up to 10 more of the
// best-matching tags in the archive's vocabulary or already in use (see
// `GET /api/tags/used`), each rendered as its own colored `TagBadge` (user
// request -- every tag has one color shown identically everywhere), leaving
// out the ones already on the file.
export function QuickTagAdd({ fileId, onTagAdded, open: controlledOpen, onOpenChange }: QuickTagAddProps) {
  const { t } = useTranslation()
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false)
  const open = controlledOpen ?? uncontrolledOpen
  function setOpen(next: boolean) {
    if (controlledOpen === undefined) {
      setUncontrolledOpen(next)
    }
    onOpenChange?.(next)
  }
  const [value, setValue] = useState('')
  useExclusiveMenu(
    'quick-tag',
    open,
    () => {
      setOpen(false)
      setValue('')
    },
    fileId,
  )
  const [suggestions, setSuggestions] = useState<Tag[]>([])
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Brief "just picked this" pulse on the clicked suggestion (user report --
  // this popover stays open to add more tags in a row, but a click on a
  // suggestion gave no sign it had registered at all before the list
  // possibly reshuffled; see TagBadge.tsx's `confirmed` prop).
  const [confirmedId, setConfirmedId] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const fileTags = useFileTags(fileId, open)
  const quickTag = useQuickTag(fileId, () => {
    void fileTags.refetch()
    onTagAdded?.()
  })
  const aiStatus = quickTag.state?.status ?? 'idle'
  const ownTags = fileTags.tags.filter((tag) => !tag.is_user_defined)
  const ownTagIds = new Set(fileTags.tags.map((tag) => tag.tag_id))

  // Opening the popover is what "seeing" the AI result means.
  const { markSeen } = quickTag
  const unseen = quickTag.state?.unseen ?? false
  useEffect(() => {
    if (open && unseen && aiStatus !== 'running') {
      markSeen()
    }
  }, [open, unseen, aiStatus, markSeen])

  // Key for "tag with AI" that works with the popover open or closed (user
  // request): A from anywhere in the player/viewer, Alt+A also from inside the
  // popover's text field. Starts the background run and does nothing else --
  // the dot on the tag button shows it working and, later, ready.
  // Re-registered each render so it always targets the file on screen.
  useEffect(() => {
    function handleKeyDown(event: globalThis.KeyboardEvent) {
      if (event.defaultPrevented || event.repeat) {
        return
      }
      const plain = matchesHotkey(event, 'aiTags') && !isTypingTarget(event.target)
      if (!plain && !matchesHotkey(event, 'quickAiTag')) {
        return
      }
      event.preventDefault()
      if (aiStatus !== 'running') {
        void quickTag.start()
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  })

  useEffect(() => {
    if (!open) {
      return
    }
    let cancelled = false
    const timer = setTimeout(() => {
      void (async () => {
        try {
          const query = value.trim()
          const data = await api<{ tags: Tag[] }>(
            `/api/tags/used?${new URLSearchParams({ query, limit: '200', include_unused: 'true' })}`,
          )
          if (!cancelled) {
            // While typing, show every match (not just the 10-per-block cap
            // meant to keep the empty-input list compact).
            // User-defined tags are left out (user request): they have their
            // own button, so this one stays the AI-vocabulary + ad-hoc side.
            const pool = data.tags.filter((tag) => !tag.is_user_defined)
            setSuggestions(buildTagSuggestions(getRecentTags(), pool, query ? 50 : 10))
          }
        } catch {
          if (!cancelled) {
            setSuggestions([])
          }
        }
      })()
    }, value.trim() ? 250 : 0)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [open, value])

  // `confirmId` is the clicked suggestion's tag id (omitted for a free-typed
  // name, which has no badge to animate).
  async function handleAdd(displayName: string, confirmId?: string) {
    const trimmed = displayName.trim()
    if (!trimmed || adding) {
      return
    }
    setAdding(true)
    setError(null)
    try {
      await api(`/api/files/${fileId}/tags`, {
        method: 'POST',
        body: { display_name: trimmed },
      })
      recordRecentTag(trimmed)
      setValue('')
      void fileTags.refetch()
      onTagAdded?.()
      if (hasPrimaryKeyboard() || document.activeElement === inputRef.current) {
        inputRef.current?.focus()
      }
      if (confirmId) {
        setConfirmedId(confirmId)
        window.setTimeout(() => setConfirmedId(null), 350)
      }
    } catch {
      setError(t('library.tagsAddError'))
    } finally {
      setAdding(false)
    }
  }

  async function handleRemove(tagId: string) {
    setError(null)
    try {
      await fileTags.remove(tagId)
      onTagAdded?.()
    } catch {
      setError(t('library.tagsRemoveError'))
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    void handleAdd(value)
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Escape') {
      event.stopPropagation()
      setOpen(false)
      setValue('')
    }
  }

  function toggleOpen() {
    const next = !open
    if (next) {
      setValue('')
      setError(null)
    }
    setOpen(next)
  }

  // Dot on the toggle: amber while the model works, green once its tags are
  // waiting to be looked at, red if the run failed.
  const dot =
    aiStatus === 'running'
      ? 'running'
      : quickTag.startError
        ? 'error'
        : quickTag.state?.unseen && (aiStatus === 'done' || aiStatus === 'error')
        ? aiStatus === 'done'
          ? 'ready'
          : 'error'
        : null
  const dotTitle =
    dot === 'running'
      ? t('library.quickAiTagRunningDot')
      : dot === 'ready'
        ? t('library.quickAiTagReadyDot')
        : dot === 'error'
          ? (quickTag.startError ?? t('library.quickAiTagError', { message: quickTag.state?.error ?? '' }))
          : undefined

  const visibleSuggestions = suggestions.filter((tag) => !ownTagIds.has(tag.id))

  return (
    <div className="quick-tag-add" onClick={(event) => event.stopPropagation()}>
      <button
        type="button"
        className="quick-tag-add__toggle"
        aria-label={t('library.tagsAddButton')}
        title={withHotkey(dotTitle ?? t('hint.tags'), 'tags')}
        onClick={toggleOpen}
      >
        {open ? <X size={16} /> : <TagIcon size={16} />}
        {!open && dot && <span className={`quick-tag-add__dot quick-tag-add__dot--${dot}`} aria-hidden="true" />}
      </button>
      {open && (
        <form className="quick-tag-add__form" onSubmit={handleSubmit}>
          <div className="quick-tag-add__ai">
            <button
              type="button"
              className="quick-tag-add__ai-button"
              disabled={aiStatus === 'running'}
              title={`${t('hint.quickAiTag')} (${HOTKEYS.aiTags.label} / ${HOTKEYS.quickAiTag.label})`}
              onClick={() => void quickTag.start()}
            >
              {aiStatus === 'running' ? <Loader2 size={14} className="quick-tag-add__spin" /> : <Bot size={14} />}
              {aiStatus === 'running' ? t('library.quickAiTagRunning') : t('library.quickAiTag')}
            </button>
            {aiStatus === 'done' && (
              <span className="quick-tag-add__ai-status">
                {quickTag.state && quickTag.state.tag_count > 0
                  ? t('library.quickAiTagDone', { count: quickTag.state.tag_count })
                  : t('library.quickAiTagNothingNew')}
              </span>
            )}
            {aiStatus === 'error' && (
              <span className="quick-tag-add__ai-status quick-tag-add__ai-status--error">
                {t('library.quickAiTagError', { message: quickTag.state?.error ?? '' })}
              </span>
            )}
            {quickTag.startError && (
              <span className="quick-tag-add__ai-status quick-tag-add__ai-status--error">{quickTag.startError}</span>
            )}
            {quickTag.state?.model_name && aiStatus !== 'idle' && (
              <span className="quick-tag-add__ai-status">
                {t('library.quickAiTagModel', { model: quickTag.state.model_name })}
              </span>
            )}
          </div>
          <FileTagChips
            title={t('library.tagsCurrentTitle')}
            tags={ownTags}
            onRemove={(tagId) => void handleRemove(tagId)}
            emptyText={t('library.tagsCurrentNone')}
          />
          <input
            ref={inputRef}
            type="text"
            // Not on a phone: it would raise the screen keyboard when all the
            // user wants is to tap a suggested tag.
            autoFocus={hasPrimaryKeyboard()}
            className="quick-tag-add__input"
            placeholder={t('library.tagsAddPlaceholder')}
            value={value}
            onChange={(event) => setValue(event.target.value)}
            onKeyDown={handleKeyDown}
            disabled={adding}
          />
          {visibleSuggestions.length > 0 && (
            <div className="quick-tag-add__suggestions">
              {visibleSuggestions.map((tag) => (
                <TagBadge
                  key={tag.id}
                  displayName={tag.display_name}
                  color={tag.color}
                  confirmed={confirmedId === tag.id}
                  onClick={adding ? undefined : () => void handleAdd(tag.display_name, tag.id)}
                />
              ))}
            </div>
          )}
          {error && <p className="quick-tag-add__error">{error}</p>}
        </form>
      )}
    </div>
  )
}
