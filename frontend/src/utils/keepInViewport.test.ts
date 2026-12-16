// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { keepInViewport } from './keepInViewport'

function menuAt(left: number, width: number): HTMLElement {
  const node = document.createElement('div')
  node.getBoundingClientRect = () =>
    ({ left, right: left + width, top: 0, bottom: 10, width, height: 10, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
  return node
}

function setViewportWidth(width: number) {
  Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: width })
}

describe('keepInViewport', () => {
  afterEach(() => {
    delete (document.documentElement as { clientWidth?: number }).clientWidth
  })

  it('leaves a menu that already fits alone', () => {
    setViewportWidth(375)
    const node = menuAt(31, 220)
    keepInViewport(node)
    expect(node.style.translate).toBe('')
  })

  it('pulls a menu that runs off the right edge back inside', () => {
    setViewportWidth(375)
    const node = menuAt(315, 274)
    keepInViewport(node)
    // right edge 589 -> 367 (viewport minus the 8px margin)
    expect(node.style.translate).toBe('-222px 0')
  })

  it('pushes a menu that starts left of the screen back inside', () => {
    setViewportWidth(375)
    const node = menuAt(-40, 200)
    keepInViewport(node)
    expect(node.style.translate).toBe('48px 0')
  })

  it('ignores a missing node', () => {
    expect(() => keepInViewport(null)).not.toThrow()
  })
})
