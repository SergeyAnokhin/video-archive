// Vertical swipe (mouse drag or finger, either direction) over the video that
// closes the player -- same effect as its X button.
export const SWIPE_MIN_DISTANCE_PX = 80
// How much more vertical than horizontal the gesture must be, so a diagonal
// or sideways drag (e.g. scrubbing) is never mistaken for a close swipe.
export const SWIPE_VERTICAL_DOMINANCE = 1.5

export function isCloseSwipe(dx: number, dy: number): boolean {
  const absDy = Math.abs(dy)
  return absDy >= SWIPE_MIN_DISTANCE_PX && absDy >= Math.abs(dx) * SWIPE_VERTICAL_DOMINANCE
}
