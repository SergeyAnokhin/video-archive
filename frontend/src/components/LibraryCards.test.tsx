// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import '../i18n'
import type { FileEntry } from '../types/api'
import { FileCard } from './LibraryCards'

afterEach(cleanup)

const FILE = {
  id: 'f1',
  file_name: 'clip.mp4',
  extension: 'mp4',
  size_bytes: 1000,
  is_video_supported: true,
  is_image_supported: false,
  has_preview_asset: false,
  converted_at: null,
} as FileEntry

function card(converting?: 'running' | 'queued') {
  return render(<FileCard file={FILE} converting={converting} onPlay={() => undefined} onInfo={() => undefined} onDelete={() => undefined} />)
}

describe('FileCard conversion marker', () => {
  it('shows nothing for an ordinary card', () => {
    card()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('marks a file being encoded and one waiting in the queue differently', () => {
    card('running')
    expect(screen.getByRole('status').getAttribute('title')).toMatch(/Converting now|Идёт конвертация/)
    cleanup()
    card('queued')
    expect(screen.getByRole('status').getAttribute('title')).toMatch(/Waiting for conversion|Ждёт конвертации/)
  })
})
