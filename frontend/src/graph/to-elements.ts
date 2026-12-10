// Pure mapping from API graph nodes to Cytoscape element definitions.
import type { ElementDefinition } from 'cytoscape'
import type { components } from '../api/schema'
import { routeTo } from './path-highlight'

export type GraphNode = components['schemas']['GraphNode']
export type GraphStep = components['schemas']['StepOut']

export function isDrawnKind(kind: GraphNode['kind']): boolean {
  return kind === 'root' || kind === 'intake' || kind === 'waypoint'
}

function anchorOf(byId: ReadonlyMap<string, GraphNode>, id: string): string | undefined {
  const seen = new Set<string>()
  let node = byId.get(id)
  while (node && !seen.has(node.id)) {
    if (isDrawnKind(node.kind)) return node.id
    seen.add(node.id)
    node = node.parent_id ? byId.get(node.parent_id) : undefined
  }
}

/** The closest canvas node at or above id, or id itself if no anchor is available. */
export function drawnAnchor(nodes: GraphNode[], id: string): string {
  return anchorOf(new Map(nodes.map((n) => [n.id, n])), id) ?? id
}

/** The canvas node that stays current when opening a call from its step. */
export function selectionAnchor(nodes: GraphNode[], id: string): string {
  const node = nodes.find((n) => n.id === id)
  if (node && isDrawnKind(node.kind)) return id
  if (node?.step_id) {
    const end = nodes.find((n) => n.step_id === node.step_id && isDrawnKind(n.kind))
    if (end) return end.id
  }
  return drawnAnchor(nodes, id)
}

export interface ActiveStep {
  /** The node being steered (the root for the Overview). */
  nodeId: string
  status: 'queued' | 'running'
}

export interface ToElementsOptions {
  selectedId?: string | null | undefined
  activeStep?: ActiveStep | null | undefined
  /** Every open step; several may target one node, and running wins over queued. */
  activeSteps?: readonly ActiveStep[] | undefined
  /** The session detail's steps, oldest first. */
  steps?: readonly GraphStep[] | undefined
}

/** Node id → the status shown on it (running wins when several steps target one node). */
export function activeByNode(steps: readonly ActiveStep[]): Map<string, ActiveStep['status']> {
  const out = new Map<string, ActiveStep['status']>()
  for (const s of steps) {
    if (out.get(s.nodeId) !== 'running') out.set(s.nodeId, s.status)
  }
  return out
}

/** Text shown for a node: waypoint title, tool name, or an error/blocked marker. */
export function nodeTitle(n: GraphNode): string {
  switch (n.kind) {
    case 'waypoint':
      return n.waypoint?.title ?? 'Waypoint'
    case 'tool':
      return n.tool?.name ?? 'tool'
    case 'blocked':
      return n.tool?.name ? `${n.tool.name} (blocked)` : 'Blocked'
    case 'error':
      return n.error ?? 'Error'
    case 'intake':
      return n.intake?.title ?? 'Intake'
    case 'root':
      return 'Start'
  }
}

/** Id of the most recent waypoint (the default route target); the root when there is none. */
export function latestWaypointId(nodes: GraphNode[]): string | null {
  let best: GraphNode | null = null
  for (const n of nodes) {
    if (n.kind !== 'waypoint') continue
    if (!best || n.created_at >= best.created_at) best = n
  }
  return (
    best?.id ??
    nodes.find((n) => n.kind === 'intake')?.id ??
    nodes.find((n) => n.kind === 'root')?.id ??
    null
  )
}

/** Number of waypoints that descend from each node: the weight that sizes a waypoint disc. */
function waypointDescendants(nodes: GraphNode[]): Map<string, number> {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const count = new Map<string, number>()
  for (const n of nodes) {
    if (n.kind !== 'waypoint') continue
    const seen = new Set<string>([n.id])
    let cur = n.parent_id ? byId.get(n.parent_id) : undefined
    while (cur && !seen.has(cur.id)) {
      seen.add(cur.id)
      count.set(cur.id, (count.get(cur.id) ?? 0) + 1)
      cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
    }
  }
  return count
}

/** Waypoint disc radius: 6px for a leaf, growing with descendants, capped at 14. */
export function waypointRadius(descendants: number): number {
  return Math.min(14, 6 + Math.round(2.2 * Math.sqrt(descendants)))
}

/** Counts shown in the figure key. */
export function figureCounts(nodes: GraphNode[]): { waypoints: number } {
  return { waypoints: nodes.filter((n) => n.kind === 'waypoint').length }
}

/**
 * The One Number Rule (DESIGN.md): a waypoint's number is its 1-based order by created_at.
 * The chart, the path trail and the panel must all use this function.
 */
export function stepNumbers(nodes: GraphNode[]): Map<string, number> {
  const waypoints = nodes
    .filter((n) => n.kind === 'waypoint')
    .sort((a, b) => (a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : 0))
  const out = new Map<string, number>()
  for (const n of waypoints) out.set(n.id, out.size + 1)
  return out
}

export interface VisibleFailure {
  step: GraphStep
  /** The stored parent when drawn, else its nearest drawn ancestor (root for Intake). */
  anchorId: string
}

/**
 * The failure notices, oldest first: steps with status error or interrupted that are not
 * dismissed and not superseded (an Intake or Overview step followed by a later step with the
 * same wedge, any status). A failure with no drawn anchor is not shown. The panel's notices
 * and the canvas "N failed" line both come from this list.
 */
export function visibleFailures(
  steps: readonly GraphStep[],
  nodes: GraphNode[],
  byId: ReadonlyMap<string, GraphNode> = new Map(nodes.map((n) => [n.id, n])),
): VisibleFailure[] {
  const rootId = nodes.find((n) => n.kind === 'root')?.id
  const out: VisibleFailure[] = []
  const seen = new Set<string>()
  for (const step of steps.toReversed()) {
    if (step.wedge === 'intake' || step.wedge === 'overview') {
      if (seen.has(step.wedge)) continue
      seen.add(step.wedge)
    }
    if (step.dismissed || (step.status !== 'error' && step.status !== 'interrupted')) continue
    const parent = step.parent_node_id ?? rootId
    const anchorId = parent ? anchorOf(byId, parent) : undefined
    if (anchorId) out.push({ step, anchorId })
  }
  return out.reverse()
}

function failuresByAnchor(
  steps: readonly GraphStep[],
  nodes: GraphNode[],
  byId: ReadonlyMap<string, GraphNode>,
): Map<string, number> {
  const counts = new Map<string, number>()
  for (const { anchorId } of visibleFailures(steps, nodes, byId)) {
    counts.set(anchorId, (counts.get(anchorId) ?? 0) + 1)
  }
  return counts
}

export function toElements(nodes: GraphNode[], opts: ToElementsOptions = {}): ElementDefinition[] {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const drawn = nodes
    .filter((n) => isDrawnKind(n.kind))
    .map((n) => ({
      ...n,
      parent_id: n.parent_id ? (anchorOf(byId, n.parent_id) ?? null) : null,
    }))
  const selected = opts.selectedId ? selectionAnchor(nodes, opts.selectedId) : null
  const currentId = drawn.some((n) => n.id === selected) ? selected : latestWaypointId(drawn)
  const route = currentId ? routeTo(drawn, currentId) : new Set<string>()
  const weight = waypointDescendants(drawn)
  const numbers = stepNumbers(drawn)
  const active = activeByNode(
    [...(opts.activeStep ? [opts.activeStep] : []), ...(opts.activeSteps ?? [])].map((step) => ({
      ...step,
      nodeId: anchorOf(byId, step.nodeId) ?? step.nodeId,
    })),
  )
  const awaitingIntake =
    !opts.steps?.some((step) => step.wedge === 'overview') &&
    !drawn.some((node) => node.kind === 'waypoint')
  const failures = failuresByAnchor(opts.steps ?? [], nodes, byId)
  // Policy-blocked commands per step, shown on the step's final waypoint ("N blocked").
  const blockedByStep = new Map<string, number>()
  for (const n of nodes) {
    if (n.kind === 'blocked' && n.step_id) {
      blockedByStep.set(n.step_id, (blockedByStep.get(n.step_id) ?? 0) + 1)
    }
  }
  const out: ElementDefinition[] = []
  for (const n of drawn) {
    const on = route.has(n.id)
    const classes: string[] = [n.kind, on ? 'route' : 'off']
    if (n.id === currentId) classes.push('current')
    const num = numbers.get(n.id) ?? null
    const lines = [nodeTitle(n)]
    const status = active.get(n.id)
    if (status === 'running' || (n.kind === 'intake' && on && awaitingIntake && !status))
      classes.push('pulse')
    if (status === 'queued') {
      classes.push('queued')
      lines.push('Queued')
    }
    const blockedCount =
      n.kind === 'waypoint' && n.step_id ? (blockedByStep.get(n.step_id) ?? 0) : 0
    const failedCount = failures.get(n.id) ?? 0
    const captions = []
    if (blockedCount) captions.push(`${blockedCount} blocked`)
    if (failedCount) captions.push(`${failedCount} failed`)
    // Invisible separators keep Cytoscape from trimming the space reserved for the SVG text.
    const numberSpace = num === null ? '' : `\u2063${'\u2007'.repeat(String(num).length)}\u2002`
    const canvasLabel = [
      ...lines,
      ...captions.map((line) => '\u00a0'.repeat(line.length * 2) + '\u2063'),
    ].join('\n')
    const radius =
      n.kind === 'root' ? 12 : n.kind === 'intake' ? 9 : waypointRadius(weight.get(n.id) ?? 0)
    out.push({
      group: 'nodes',
      data: {
        id: n.id,
        parentId: n.parent_id,
        kind: n.kind,
        size: radius * 2,
        step: num,
        onRoute: on,
        label: (num === null ? '' : `${num}\u2002`) + [...lines, ...captions].join('\n'),
        canvasLabel: numberSpace + canvasLabel,
        blockedCount,
        failedCount,
      },
      classes: classes.join(' '),
    })
  }
  for (const n of drawn) {
    if (!n.parent_id) continue
    const cls = route.has(n.id) && route.has(n.parent_id) ? 'route' : 'off'
    out.push({
      group: 'edges',
      data: { id: `e-${n.id}`, source: n.parent_id, target: n.id },
      classes: cls,
    })
  }
  return out
}
