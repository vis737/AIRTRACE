/**
 * Exact port of RuView's `ui/mobile/src/utils/colorMap.ts`.
 *
 * value 0.0 -> blue, 0.5 -> green, 1.0 -> red.
 */
export function valueToColor(v) {
  const clamped = Math.max(0, Math.min(1, v))

  let r, g, b
  if (clamped < 0.5) {
    const t = clamped * 2
    r = 0
    g = t
    b = 1 - t
  } else {
    const t = (clamped - 0.5) * 2
    r = t
    g = 1 - t
    b = 0
  }

  return [r, g, b]
}

export function valueToCss(v, alpha = 1) {
  const [r, g, b] = valueToColor(v)
  return `rgba(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)}, ${alpha})`
}

export const GRID_SIZE = 20
