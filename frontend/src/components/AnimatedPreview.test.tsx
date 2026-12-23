// @vitest-environment jsdom
import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AnimatedPreview } from './AnimatedPreview'

const URLS: [string, string] = ['/preview.mp4?v=1', '/preview.gif?v=1']

let scroll: (visible: boolean) => void

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
        scroll = (isIntersecting) => act(() => callback([{ isIntersecting }]))
      }
      observe() {}
      disconnect() {}
    },
  )
  // jsdom does not implement it.
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockReturnValue()
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function show() {
  const { container, unmount } = render(<AnimatedPreview urls={URLS} fallback={<b>fallback</b>} />)
  return {
    unmount,
    video: () => container.querySelector('video'),
    image: () => container.querySelector('img'),
    fallback: () => container.querySelector('b'),
  }
}

describe('AnimatedPreview', () => {
  it('loads the MP4 only while it is on screen', () => {
    const { video } = show()
    expect(video()!.getAttribute('src')).toBeNull()

    scroll(true)
    expect(video()!.getAttribute('src')).toBe(URLS[0])
    expect(video()!.muted).toBe(true)

    scroll(false)
    expect(video()!.getAttribute('src')).toBeNull()
    expect(HTMLMediaElement.prototype.load).toHaveBeenCalled()

    scroll(true)
    expect(video()!.getAttribute('src')).toBe(URLS[0])
  })

  it('releases the player when the folder is left', () => {
    const { video, unmount } = show()
    scroll(true)
    const element = video()!
    unmount()
    expect(element.getAttribute('src')).toBeNull()
    expect(HTMLMediaElement.prototype.load).toHaveBeenCalledTimes(1)
  })

  it('shows the GIF of an old preview at once when there is no MP4', () => {
    const { video, image } = show()
    scroll(true)
    fireEvent.error(video()!)
    expect(video()).toBeNull()
    expect(image()!.getAttribute('src')).toBe(URLS[1])
  })

  it('returns to the MP4 after a delay when neither loaded, then gives up', () => {
    const { video, image, fallback } = show()
    for (const retry of [1, 2, 3]) {
      scroll(true)
      fireEvent.error(video()!)
      fireEvent.error(image()!)
      if (retry === 3) break
      expect(video()).toBeNull()
      act(() => vi.advanceTimersByTime(10_000))
      scroll(true)
      expect(video()!.getAttribute('src')).toBe(`${URLS[0]}&_retry=${retry}`)
    }
    expect(fallback()).not.toBeNull()
  })
})
