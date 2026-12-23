// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ActiveSearch } from '../utils/searchQuery'
import { useAppLocation } from './useAppLocation'
import { useEscapeClose } from './useEscapeClose'

const SEARCH: ActiveSearch = { scope: 'all', label: 'cat', value: 'cat' }

function start(url = '/') {
  window.history.replaceState(null, '', url)
  const { result } = renderHook(() => useAppLocation())
  return {
    here: () => result.current[0],
    go: (patch: Parameters<(typeof result.current)[1]>[0]) => act(() => result.current[1](patch)),
  }
}

const back = () => act(() => window.history.back())
const forward = () => act(() => window.history.forward())

describe('useAppLocation', () => {
  // jsdom keeps one history for the file: forget what an earlier test left ahead.
  beforeEach(() => window.history.pushState(null, '', '/'))
  afterEach(cleanup)

  it('walks folders with Back and Forward and keeps the folder in the address', async () => {
    const { here, go } = start()
    go({ path: 'Отпуск' })
    go({ path: 'Отпуск/2019 & co' })
    expect(new URLSearchParams(window.location.search).get('path')).toBe('Отпуск/2019 & co')

    back()
    await waitFor(() => expect(here().path).toBe('Отпуск'))
    back()
    await waitFor(() => expect(here().path).toBe(''))
    expect(window.location.search).toBe('')
    forward()
    await waitFor(() => expect(here().path).toBe('Отпуск'))
  })

  it('opens the folder from the address after a reload', () => {
    expect(start('/?path=a/b').here()).toMatchObject({ path: 'a/b', search: null, largest: false })
  })

  it('returns to the search results a folder was opened from', async () => {
    const { here, go } = start()
    go({ search: SEARCH })
    go({ path: 'cats', search: null })
    back()
    await waitFor(() => expect(here()).toMatchObject({ path: '', search: SEARCH }))
    back()
    await waitFor(() => expect(here().search).toBeNull())
  })

  it('does not add a step for opening the folder already on screen', async () => {
    const { here, go } = start()
    go({ path: 'a' })
    go({ path: 'a' })
    back()
    await waitFor(() => expect(here().path).toBe(''))
  })

  it('closes an open dialog instead of leaving the folder', async () => {
    const { here, go } = start()
    go({ path: 'a' })
    go({ path: 'a/b' })
    const onClose = vi.fn()
    const dialog = renderHook(() => useEscapeClose(onClose))

    back()
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(window.location.search).toBe('?path=a/b'))
    expect(here().path).toBe('a/b')

    dialog.unmount()
    back()
    await waitFor(() => expect(here().path).toBe('a'))
  })
})
