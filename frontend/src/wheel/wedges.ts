import type { components } from '../api/schema'

export type NextMove = components['schemas']['NextMove']

export type Slot = 'N' | 'NE' | 'E' | 'SE' | 'S' | 'SW' | 'W' | 'NW'
export type SourceKind = components['schemas']['SessionOut']['source_kind']
export type Ring = 'learn' | 'explore'
type Fixed = keyof typeof FIXED_TEMPLATES

export type Wedge = {
  slot: Slot
  label: string
  disabled: boolean
} & (
  | { id: Fixed; kind: 'fixed' }
  | { id: Ring; kind: 'ring' }
  | { id: 'custom'; kind: 'text' }
  | { id: 'allow_blocked'; kind: 'allow' }
)

export interface Direction {
  index: number
  label: string
  instruction: string
}

export type Choice =
  | { kind: 'fixed'; id: Fixed }
  | { kind: 'custom' | 'explain_back'; text: string }
  | { kind: 'direction'; d: Direction }
  | { kind: 'allow'; command: string }

export type SteerChoice = Omit<components['schemas']['SteerRequest'], 'parent_id'>

/** Slots clockwise from top; N is centred on 0 degrees, 45 degrees each. */
export const SLOTS: readonly Slot[] = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']

export const MAX_DIRECTIONS = 5

export const ALLOW_BLOCKED_INSTRUCTION = 'Run the command the captain just allowed.'

const FIXED_TEMPLATES = {
  deeper: "Go one level more detailed on this node's topic.",
  zoom_out: 'How does this fit the bigger picture?',
  show_source: 'Walk through the actual code or text for this, line by line or passage by passage.',
  simpler: 'Explain this more simply for a beginner, with an analogy.',
  quiz: 'Quiz me on this waypoint.',
  challenge:
    'Surface the assumptions and open questions, and explain what would make this waypoint wrong.',
} as const

/** First ring: fixed verbs only. Model text never appears here. NW stays empty. */
export function firstRing(opts: {
  hasDirections: boolean
  allowBlocked: boolean
  sourceKind?: SourceKind
}): Wedge[] {
  const ring: Wedge[] = [
    { id: 'deeper', slot: 'N', label: 'Deeper', disabled: false, kind: 'fixed' },
    { id: 'explore', slot: 'NE', label: 'Explore…', disabled: !opts.hasDirections, kind: 'ring' },
    { id: 'show_source', slot: 'E', label: 'Show source', disabled: false, kind: 'fixed' },
    { id: 'learn', slot: 'SE', label: 'Learn…', disabled: false, kind: 'ring' },
    { id: 'zoom_out', slot: 'S', label: 'Zoom out', disabled: false, kind: 'fixed' },
    { id: 'custom', slot: 'SW', label: 'Custom…', disabled: false, kind: 'text' },
  ]
  if (opts.allowBlocked && (opts.sourceKind ?? 'github_repo') === 'github_repo') {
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

export const learnRing = [
  { id: 'simpler', label: 'Simpler' },
  { id: 'explain_back', label: 'Explain it back' },
  { id: 'quiz', label: 'Quiz me' },
  { id: 'challenge', label: 'Challenge' },
] as const

export const EXPLAIN_BACK_PLACEHOLDER = 'Walk through how it works, step by step.'

const TARGET_ORDER: NextMove['target'][] = ['unknown_prerequisite', 'goal', 'assumption', 'tangent']

/** Rank by target before trimming. Stable sort keeps the server order within a target. */
export function exploreRing(nextMoves: NextMove[]): Direction[] {
  return nextMoves
    .filter((m) => m.label.trim() !== '' && m.instruction.trim() !== '')
    .sort((a, b) => TARGET_ORDER.indexOf(a.target) - TARGET_ORDER.indexOf(b.target))
    .slice(0, MAX_DIRECTIONS)
    .map((m, index) => ({ index, label: m.label, instruction: m.instruction }))
}

export function steerBody(choice: Choice): SteerChoice {
  switch (choice.kind) {
    case 'fixed':
      return { wedge: choice.id, instruction: FIXED_TEMPLATES[choice.id] }
    case 'custom':
    case 'explain_back': {
      const text = choice.text.trim()
      if (text === '') throw new Error('Custom steer needs text')
      return { wedge: choice.kind, instruction: text }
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
