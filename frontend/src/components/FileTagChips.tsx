import { useTranslation } from 'react-i18next'
import type { FileTagAssignment } from '../types/api'
import { TagBadge } from './TagBadge'
import './QuickTagAdd.css'

interface FileTagChipsProps {
  title: string
  tags: FileTagAssignment[]
  onRemove: (tagId: string) => void
  // Shown instead of the list when there are no tags; omit to render nothing.
  emptyText?: string
}

// The tags already on a file, each with its own remove button -- the "what is
// on this file right now" block of the playback screen's tag popovers. A tag
// an AI model assigned also shows its match percentage.
export function FileTagChips({ title, tags, onRemove, emptyText }: FileTagChipsProps) {
  const { t } = useTranslation()
  if (tags.length === 0 && !emptyText) {
    return null
  }
  return (
    <div className="file-tag-chips">
      <span className="file-tag-chips__title">{title}</span>
      {tags.length === 0 ? (
        <span className="file-tag-chips__empty">{emptyText}</span>
      ) : (
        <div className="file-tag-chips__list">
          {tags.map((tag) => {
            const fromModel = tag.provider_name !== null && tag.provider_name !== 'manual' && tag.provider_name !== 'tuning'
            return (
              <TagBadge
                key={tag.tag_id}
                displayName={tag.display_name}
                color={tag.color}
                scoreLabel={fromModel ? `${tag.score}%` : undefined}
                title={fromModel && tag.model_name ? t('library.tagsModelLabel', { model: tag.model_name }) : undefined}
                onRemove={() => onRemove(tag.tag_id)}
                removeLabel={t('library.tagsRemove', { name: tag.display_name })}
              />
            )
          })}
        </div>
      )}
    </div>
  )
}
