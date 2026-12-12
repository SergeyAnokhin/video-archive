import { describe, expect, it } from 'vitest'
import { isCloseSwipe } from './swipeToClose'

describe('isCloseSwipe', () => {
  it('accepts a long vertical swipe in either direction', () => {
    expect(isCloseSwipe(0, 120)).toBe(true)
    expect(isCloseSwipe(0, -120)).toBe(true)
  })

  it('rejects a short movement', () => {
    expect(isCloseSwipe(0, 40)).toBe(false)
  })

  it('rejects a horizontal or diagonal drag', () => {
    expect(isCloseSwipe(200, 100)).toBe(false)
    expect(isCloseSwipe(90, 100)).toBe(false)
  })

  it('tolerates a slightly crooked vertical swipe', () => {
    expect(isCloseSwipe(30, 100)).toBe(true)
  })
})
