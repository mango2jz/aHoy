import { describe, expect, it } from 'vitest'
import {
  R_OUT,
  RING_IN,
  RING_OUT,
  clampWheelCenter,
  ringAngles,
  ringLabelBox,
  slotLabelBox,
  type Box,
} from '../src/wheel/geometry'
import { SLOTS, learnRing } from '../src/wheel/wedges'

const corners = (b: Box): [number, number][] => [
  [b.x, b.y],
  [b.x + b.w, b.y],
  [b.x, b.y + b.h],
  [b.x + b.w, b.y + b.h],
]
const overlaps = (a: Box, b: Box) =>
  a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
// Degrees clockwise from north, as the wheel draws them.
const angleOf = ([x, y]: [number, number]) => (Math.atan2(x, -y) * 180) / Math.PI

// The longest first-ring labels the wheel shows.
const FIRST_RING = [
  'Deeper',
  'Explore…',
  'Show source',
  'Learn…',
  'Zoom out',
  'Custom…',
  'Side road',
]

describe('wheel geometry', () => {
  it('the second ring starts at or outside the first ring', () => {
    expect(RING_IN).toBeGreaterThanOrEqual(R_OUT)
    expect(RING_OUT).toBeGreaterThan(RING_IN)
  })

  it('every second-ring label box lies inside its own sector band', () => {
    for (let i = 0; i < 8; i++) {
      const [a0, a1] = ringAngles(i)
      for (const corner of corners(ringLabelBox(i))) {
        const r = Math.hypot(...corner)
        expect(r).toBeGreaterThan(RING_IN)
        expect(r).toBeLessThan(RING_OUT)
        // Normalise into the sector's own range before comparing.
        let a = angleOf(corner)
        while (a < a0) a += 360
        while (a > a1 + 1e-9 && a - 360 >= a0) a -= 360
        expect(a).toBeGreaterThan(a0)
        expect(a).toBeLessThan(a1)
      }
    }
  })

  it('no label box overlaps another, in either ring', () => {
    const inner = SLOTS.flatMap((slot) => FIRST_RING.map((label) => slotLabelBox(slot, label)))
    const outer = learnRing
      .map((_, i) => ringLabelBox(i))
      .concat([4, 5, 6, 7].map((i) => ringLabelBox(i)))
    for (const o of outer) for (const b of inner) expect(overlaps(o, b)).toBe(false)
    for (let i = 0; i < outer.length; i++)
      for (let j = i + 1; j < outer.length; j++) expect(overlaps(outer[i]!, outer[j]!)).toBe(false)
  })
})

describe('clampWheelCenter', () => {
  const bounds = { left: 0, top: 48, right: 960, bottom: 872 }
  const pad = RING_OUT + 12
  it('leaves a centre that already fits', () => {
    expect(clampWheelCenter({ x: 480, y: 460 }, bounds)).toEqual({ x: 480, y: 460 })
  })
  it('shifts a wheel opened near the top just enough to fit the outer ring', () => {
    const c = clampWheelCenter({ x: 480, y: 60 }, bounds)
    expect(c).toEqual({ x: 480, y: bounds.top + pad })
    expect(c.y - RING_OUT).toBeGreaterThanOrEqual(bounds.top)
  })
  it('clamps the left, right and bottom edges', () => {
    expect(clampWheelCenter({ x: 5, y: 460 }, bounds).x).toBe(pad)
    expect(clampWheelCenter({ x: 955, y: 460 }, bounds).x).toBe(bounds.right - pad)
    expect(clampWheelCenter({ x: 480, y: 870 }, bounds).y).toBeLessThanOrEqual(bounds.bottom - pad)
  })
  it('centres in bounds that are too small', () => {
    expect(clampWheelCenter({ x: 0, y: 0 }, { left: 0, top: 0, right: 400, bottom: 400 })).toEqual({
      x: 200,
      y: (pad + (400 - (RING_OUT + 70))) / 2,
    })
  })
})
