/** Every option from `a` to `b` inclusive, in the order of `options` and walking from `a` towards `b`
 * (so a "slower → faster" pick comes out slower first). Empty if either is not in `options`. */
export function presetRange<T extends string>(options: readonly T[], a: T, b: T): T[] {
  const from = options.indexOf(a)
  const to = options.indexOf(b)
  if (from < 0 || to < 0) return []
  const slice = options.slice(Math.min(from, to), Math.max(from, to) + 1)
  return from <= to ? [...slice] : slice.reverse()
}
