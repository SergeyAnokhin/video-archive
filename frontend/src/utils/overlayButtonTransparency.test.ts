// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import {
  loadOverlayTransparency,
  OVERLAY_TRANSPARENCY_DEFAULT,
  saveOverlayTransparency,
} from './overlayButtonTransparency'

afterEach(() => window.localStorage.clear())

describe('overlay button transparency', () => {
  it('defaults to 45 % (the original 0.55 alpha), 0 is solid and 100 is invisible', () => {
    expect(loadOverlayTransparency()).toBe(OVERLAY_TRANSPARENCY_DEFAULT)
    saveOverlayTransparency(45)
    expect(document.documentElement.style.getPropertyValue('--overlay-btn-alpha')).toBe('0.55')
    saveOverlayTransparency(0)
    expect(document.documentElement.style.getPropertyValue('--overlay-btn-alpha')).toBe('1')
    saveOverlayTransparency(100)
    expect(document.documentElement.style.getPropertyValue('--overlay-btn-alpha')).toBe('0')
  })

  it('clamps and remembers the value', () => {
    expect(saveOverlayTransparency(250)).toBe(100)
    expect(loadOverlayTransparency()).toBe(100)
    expect(saveOverlayTransparency(-5)).toBe(0)
  })
})
