import { useCallback, useEffect, useState } from 'react'
import { api, tryApi } from '../api/client'
import type { FileTagAssignment } from '../types/api'

// The tags currently on one file, for the playback screen's tag popovers
// (user request: see what is already assigned and remove/add right there).
// Loads when `active` turns true (a popover opens) and again on `refetch()`;
// switching files drops the previous file's list at once so a stale one is
// never shown against the new video.
export function useFileTags(fileId: string, active: boolean) {
  const [tags, setTags] = useState<FileTagAssignment[]>([])

  const refetch = useCallback(async () => {
    const data = await tryApi<{ tags: FileTagAssignment[] }>(`/api/files/${fileId}/tags`)
    if (data) {
      setTags(data.tags)
    }
  }, [fileId])

  useEffect(() => {
    setTags([])
  }, [fileId])

  useEffect(() => {
    if (active) {
      void refetch()
    }
  }, [active, refetch])

  // Throws when the request fails so the caller can show its own error.
  const remove = useCallback(
    async (tagId: string) => {
      await api(`/api/files/${fileId}/tags/${tagId}`, { method: 'DELETE' })
      setTags((current) => current.filter((tag) => tag.tag_id !== tagId))
    },
    [fileId],
  )

  return { tags, refetch, remove }
}
