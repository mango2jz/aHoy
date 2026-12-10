import type { Slot } from './wedges'

/** First ring: wedges between the hub and R_OUT; labels sit at SLOT_LABEL_R. */
export const R_IN = 48
export const R_OUT = 172
export const SLOT_LABEL_R = 112
/** Second ring (Learn… / Explore…): adjoining 45° sectors outside the first ring. */
export const RING_IN = R_OUT
export const RING_OUT = 276
export const RING_STEP = 45
export const RING_START = -RING_STEP / 2
/** A second-ring label box (wrapped label text), centred in the ring's band. */
export const RING_LABEL_W = 80
export const RING_LABEL_H = 48
export const RING_LABEL_R = (RING_IN + RING_OUT) / 2
export const SVG_HALF = 300

export const SLOT_DEG: Record<Slot, number> = {
  N: 0,
  NE: 45,
  E: 90,
  SE: 135,
  S: 180,
  SW: 225,
  W: 270,
  NW: 315,
}

export const f = (n: number) => Math.round(n * 100) / 100
export const pol = (r: number, deg: number): [number, number] => [
  r * Math.sin((deg * Math.PI) / 180),
  -r * Math.cos((deg * Math.PI) / 180),
]

/** Annular sector, coordinates relative to the dial centre. */
export function sector(rIn: number, rOut: number, a0: number, a1: number): string {
  const [x0, y0] = pol(rOut, a0)
  const [x1, y1] = pol(rOut, a1)
  const [x2, y2] = pol(rIn, a1)
  const [x3, y3] = pol(rIn, a0)
  return `M${f(x0)},${f(y0)} A${rOut},${rOut} 0 0 1 ${f(x1)},${f(y1)} L${f(x2)},${f(y2)} A${rIn},${rIn} 0 0 0 ${f(x3)},${f(y3)} Z`
}

/** The angles (degrees clockwise from north) of second-ring sector `i`. */
export const ringAngles = (i: number): [number, number] => [
  RING_START + i * RING_STEP,
  RING_START + (i + 1) * RING_STEP,
]

export interface Box {
  x: number
  y: number
  w: number
  h: number
}

/** The label box of second-ring sector `i`; it lies wholly inside that sector's band. */
export function ringLabelBox(i: number): Box {
  const [a0, a1] = ringAngles(i)
  const [cx, cy] = pol(RING_LABEL_R, (a0 + a1) / 2)
  return { x: cx - RING_LABEL_W / 2, y: cy - RING_LABEL_H / 2, w: RING_LABEL_W, h: RING_LABEL_H }
}

/** The lines a first-ring label wraps to (long labels break at spaces). */
export const slotLabelLines = (label: string): string[] =>
  label.length > 11 ? label.split(' ') : [label]

/** First-ring label line pitch, and a generous per-character width for the title size. */
export const SLOT_LINE_H = 15
export const SLOT_CHAR_W = 8

/** An upper bound on a first-ring label's box. */
export function slotLabelBox(slot: Slot, label: string): Box {
  const lines = slotLabelLines(label)
  const [cx, cy] = pol(SLOT_LABEL_R, SLOT_DEG[slot])
  const w = Math.max(...lines.map((l) => l.length)) * SLOT_CHAR_W
  const h = lines.length * SLOT_LINE_H + 6
  return { x: cx - w / 2, y: cy - h / 2, w, h }
}

export interface Bounds {
  left: number
  top: number
  right: number
  bottom: number
}

/** Hint caption under the dial (px) that must also stay inside the bounds. */
const HINT_BELOW = 14 + 56
const EDGE_GAP = 12

/**
 * Keep the whole wheel, with its second ring open, inside `bounds`: the centre moves only as
 * far as needed. When the bounds are too small for the wheel it is centred in them.
 */
export function clampWheelCenter(
  c: { x: number; y: number },
  bounds: Bounds,
): { x: number; y: number } {
  const pad = RING_OUT + EDGE_GAP
  const fit = (v: number, lo: number, hi: number) =>
    lo > hi ? (lo + hi) / 2 : Math.min(Math.max(v, lo), hi)
  return {
    x: fit(c.x, bounds.left + pad, bounds.right - pad),
    y: fit(c.y, bounds.top + pad, bounds.bottom - Math.max(pad, RING_OUT + HINT_BELOW)),
  }
}
