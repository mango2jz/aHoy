import type { components } from '../api/schema'

export type NextMove = components['schemas']['NextMove']

export type Slot = 'N' | 'NE' | 'E' | 'SE' | 'S' | 'SW' | 'W' | 'NW'
export type WedgeId =
  'deeper' | 'explore' | 'show_code' | 'simpler' | 'zoom_out' | 'custom' | 'allow_blocked'

export interface Wedge {
  id: WedgeId
  slot: Slot
  label: string
  disabled: boolean
  kind: 'fixed' | 'ring' | 'text' | 'allow'
}

export interface Direction {
  index: number
  label: string
  instruction: string
}

export type Choice =
  | { kind: 'fixed'; id: 'deeper' | 'zoom_out' | 'show_code' | 'simpler' }
  | { kind: 'custom'; text: string }
  | { kind: 'direction'; d: Direction }
  | { kind: 'allow'; command: string }

export interface SteerChoice {
  wedge: string
  instruction: string
  allow_command?: string
}

/** Slots clockwise from top; N is centred on 0 degrees, 45 degrees each. */
export const SLOTS: readonly Slot[] = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']

export const MAX_DIRECTIONS = 5

export const ALLOW_BLOCKED_INSTRUCTION = 'Run the command the captain just allowed.'

const FIXED_TEMPLATES = {
  deeper: "Go one level more detailed on this node's topic.",
  zoom_out: 'How does this fit the bigger picture?',
  show_code: 'Walk through the actual code for this, line by line.',
  simpler: 'Explain this more simply, for someone new to the codebase.',
} as const

/** First ring: fixed verbs only. Model text never appears here. NW stays empty. */
export function firstRing(opts: { hasDirections: boolean; allowBlocked: boolean }): Wedge[] {
  const ring: Wedge[] = [
    { id: 'deeper', slot: 'N', label: 'Deeper', disabled: false, kind: 'fixed' },
    { id: 'explore', slot: 'NE', label: 'Explore…', disabled: !opts.hasDirections, kind: 'ring' },
    { id: 'show_code', slot: 'E', label: 'Show code', disabled: false, kind: 'fixed' },
    { id: 'simpler', slot: 'SE', label: 'Simpler', disabled: false, kind: 'fixed' },
    { id: 'zoom_out', slot: 'S', label: 'Zoom out', disabled: false, kind: 'fixed' },
    { id: 'custom', slot: 'SW', label: 'Custom…', disabled: false, kind: 'text' },
  ]
  if (opts.allowBlocked) {
    ring.push({
      id: 'allow_blocked',
      slot: 'W',
      label: 'Allow blocked…',
      disabled: false,
      kind: 'allow',
    })
  }
  return ring
}

/** Second ring: at most 5 model directions, server order, blank entries skipped. */
export function exploreRing(nextMoves: NextMove[]): Direction[] {
  return nextMoves
    .filter((m) => m.label.trim() !== '' && m.instruction.trim() !== '')
    .slice(0, MAX_DIRECTIONS)
    .map((m, index) => ({ index, label: m.label, instruction: m.instruction }))
}

export function steerBody(choice: Choice): SteerChoice {
  switch (choice.kind) {
    case 'fixed':
      return { wedge: choice.id, instruction: FIXED_TEMPLATES[choice.id] }
    case 'custom': {
      const text = choice.text.trim()
      if (text === '') throw new Error('Custom steer needs text')
      return { wedge: 'custom', instruction: text }
    }
    case 'direction':
      return { wedge: 'explore', instruction: choice.d.instruction }
    case 'allow':
      // The exact blocked command, unmodified; the server re-checks it against the step's blocked nodes.
      return {
        wedge: 'allow_blocked',
        instruction: ALLOW_BLOCKED_INSTRUCTION,
        allow_command: choice.command,
      }
  }
}

function clockwiseDeg(dx: number, dy: number): number {
  const deg = (Math.atan2(dx, -dy) * 180) / Math.PI
  return (deg + 360) % 360
}

/** dx, dy are screen offsets from the hub centre (dy positive = down). */
export function angleToSlot(dx: number, dy: number, slots: Slot[], deadZone = 48): Slot | null {
  if (Math.hypot(dx, dy) < deadZone) return null
  const i = Math.floor(((clockwiseDeg(dx, dy) + 22.5) % 360) / 45)
  const slot = SLOTS[i]
  return slot !== undefined && slots.includes(slot) ? slot : null
}

/** n equal arcs, arc 0 starting at startDeg (clockwise from top). */
export function angleToIndex(dx: number, dy: number, n: number, startDeg: number): number {
  const rel = (((clockwiseDeg(dx, dy) - startDeg) % 360) + 360) % 360
  return Math.min(n - 1, Math.floor(rel / (360 / n)))
}
