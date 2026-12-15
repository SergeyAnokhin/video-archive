import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Sparkles, X } from 'lucide-react'
import { api, tryApi } from '../api/client'
import { useFileTags } from '../hooks/useFileTags'
import { useExclusiveMenu } from '../hooks/useExclusiveMenu'
import { hasPrimaryKeyboard, withHotkey } from '../utils/hotkeys'
import type { Tag } from '../types/api'
import { FileTagChips } from './FileTagChips'
import { TagBadge } from './TagBadge'
import './QuickTagAdd.css'
import './UserDefinedTagButton.css'

interface UserDefinedTagButtonProps {
  fileId: string
  onTagAdded?: () => void
  // 'overlay' floats over the video/image (playback screen, reuses
  // QuickTagAdd's semi-transparent chrome); 'panel' sits inside an opaque
  // surface (FileInfoPanel).
  variant?: 'overlay' | 'panel'
  // Controlled open state (user report: opening this while QuickTagAdd was
  // already open left both popovers stacked on screen at once). Optional --
  // omitted, this falls back to managing its own open/closed state (e.g.
  // FileInfoPanel's standalone `variant="panel"` usage, which has no sibling
  // picker to coordinate with).
  open?: boolean
  onOpenChange?: (open: boolean) => void
}

// Dedicated picker for the user-defined tag pool (user request): distinct
// from the free-text add controls (`QuickTagAdd`, `FileInfoPanel`'s own
// add-tag form), which create ordinary ad-hoc tags in neither managed pool.
// Existing user-defined tags (Settings' own curated list) are offered as
// one-click picks; typing a new name creates (or promotes) one on the fly.
export function UserDefinedTagButton({
  fileId,
  onTagAdded,
  variant = 'overlay',
  open: controlledOpen,
  onOpenChange,
}: UserDefinedTagButtonProps) {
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
    'user-tag',
    open,
    () => {
      setOpen(false)
      setValue('')
    },
    fileId,
  )
  const [options, setOptions] = useState<Tag[]>([])
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Brief "just picked this" pulse on the clicked badge before the popover
  // closes (user report -- picking a tag gave no feedback that the click
  // had registered at all, see TagBadge.tsx's `confirmed` prop).
  const [confirmedId, setConfirmedId] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  // The overlay (playback/image screens) also lists this file's user-defined
  // tags with a remove button and stays open after a pick so several can be
  // added/removed in a row; the panel variant sits next to the info panel's
  // own tag list and keeps the original pick-one-and-close behaviour.
  const overlay = variant === 'overlay'
  const fileTags = useFileTags(fileId, open && overlay)
  const userTags = fileTags.tags.filter((tag) => tag.is_user_defined)
  const userTagIds = new Set(userTags.map((tag) => tag.tag_id))
  const visibleOptions = overlay ? options.filter((tag) => !userTagIds.has(tag.id)) : options

  useEffect(() => {
    if (!open) {
      return
    }
    let cancelled = false
    tryApi<{ tags: Tag[] }>('/api/tags?category=user')
      .then((data) => {
        if (!cancelled) {
          setOptions(data?.tags.filter((tag) => tag.is_active) ?? [])
        }
      })
    return () => {
      cancelled = true
    }
  }, [open])

  // `confirmId` is the clicked badge's tag id (omitted for a free-typed
  // name, which has no badge to animate) -- shows the pop+checkmark on it
  // for a beat before the popover actually closes, so picking a tag reads
  // as "yes, that one" rather than the panel just vanishing.
  async function assign(body: { tag_id: string } | { display_name: string }, confirmId?: string) {
    if (adding) {
      return
    }
    setAdding(true)
    setError(null)
    try {
      await api(`/api/files/${fileId}/tags/user-defined`, {
        method: 'POST',
        body,
      })
      setValue('')
      onTagAdded?.()
      if (overlay) {
        void fileTags.refetch()
        if (confirmId) {
          setConfirmedId(confirmId)
          window.setTimeout(() => setConfirmedId(null), 350)
        }
      } else if (confirmId) {
        setConfirmedId(confirmId)
        window.setTimeout(() => {
          setConfirmedId(null)
          setOpen(false)
        }, 350)
      } else {
        setOpen(false)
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
    const trimmed = value.trim()
    if (trimmed) {
      void assign({ display_name: trimmed })
    }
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

  const toggleClass = variant === 'overlay' ? 'quick-tag-add__toggle' : 'user-defined-tag-button__toggle'
  const formClass = variant === 'overlay' ? 'quick-tag-add__form' : 'user-defined-tag-button__form'
  const inputClass = variant === 'overlay' ? 'quick-tag-add__input' : 'user-defined-tag-button__input'
  const suggestionsClass = variant === 'overlay' ? 'quick-tag-add__suggestions' : 'user-defined-tag-button__options'
  const errorClass = variant === 'overlay' ? 'quick-tag-add__error' : 'user-defined-tag-button__error'

  return (
    <div className="user-defined-tag-button" onClick={(event) => event.stopPropagation()}>
      <button
        type="button"
        className={toggleClass}
        aria-label={t('library.userDefinedTagButton')}
        // The U shortcut exists only on the player/viewer screens (overlay).
        title={variant === 'overlay' ? withHotkey(t('hint.userTag'), 'userTags') : t('hint.userTag')}
        onClick={toggleOpen}
      >
        {open ? <X size={16} /> : <Sparkles size={16} />}
      </button>
      {open && (
        <form className={formClass} onSubmit={handleSubmit}>
          {overlay && (
            <FileTagChips
              title={t('library.userDefinedTagsCurrentTitle')}
              tags={userTags}
              onRemove={(tagId) => void handleRemove(tagId)}
              emptyText={t('library.tagsCurrentNone')}
            />
          )}
          <input
            ref={inputRef}
            type="text"
            // Not on a phone: it would raise the screen keyboard (see QuickTagAdd).
            autoFocus={hasPrimaryKeyboard()}
            className={inputClass}
            placeholder={t('library.userDefinedTagPlaceholder')}
            value={value}
            onChange={(event) => setValue(event.target.value)}
            onKeyDown={handleKeyDown}
            disabled={adding}
          />
          {visibleOptions.length > 0 && (
            <div className={suggestionsClass}>
              {visibleOptions.map((tag) => (
                <TagBadge
                  key={tag.id}
                  displayName={tag.display_name}
                  color={tag.color}
                  confirmed={confirmedId === tag.id}
                  onClick={adding ? undefined : () => void assign({ tag_id: tag.id }, tag.id)}
                />
              ))}
            </div>
          )}
          {error && <p className={errorClass}>{error}</p>}
        </form>
      )}
    </div>
  )
}
