// Ref callback for dropdown menus that are anchored to a button with
// `left: 0` / `right: 0`: after the menu mounts it is shifted sideways just
// enough to sit fully inside the viewport. Without it a menu opened from a
// button near the right edge (phone widths) runs off-screen and cannot be
// reached. Ref callbacks run before paint, so there is no visible jump.
const EDGE_MARGIN = 8

export function keepInViewport(node: HTMLElement | null): void {
  if (!node) {
    return
  }
  node.style.translate = ''
  const rect = node.getBoundingClientRect()
  const viewportWidth = document.documentElement.clientWidth
  let shift = 0
  if (rect.right > viewportWidth - EDGE_MARGIN) {
    shift = viewportWidth - EDGE_MARGIN - rect.right
  }
  if (rect.left + shift < EDGE_MARGIN) {
    shift = EDGE_MARGIN - rect.left
  }
  if (shift !== 0) {
    node.style.translate = `${Math.round(shift)}px 0`
  }
}
