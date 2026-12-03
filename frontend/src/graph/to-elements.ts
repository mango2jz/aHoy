// Pure mapping from API graph nodes to Cytoscape element definitions.
import type { ElementDefinition } from 'cytoscape'
import type { components } from '../api/schema'
import { BLOCKED_R, DOT_R, DOT_R_ROUTE, ERROR_R } from './graph-style'
import { routeTo } from './path-highlight'

export type GraphNode = components['schemas']['GraphNode']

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
  return best?.id ?? nodes.find((n) => n.kind === 'root')?.id ?? null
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

/** Disc radius: 6px for a leaf, growing with waypoint descendants, capped at 14; the root is 15. */
export function waypointRadius(descendants: number): number {
  return Math.min(14, 6 + Math.round(2.2 * Math.sqrt(descendants)))
}

/** Counts shown in the figure key. */
export function figureCounts(nodes: GraphNode[]): {
  waypoints: number
  tools: number
  blocked: number
  errors: number
} {
  const k = (kind: GraphNode['kind']): number => nodes.filter((n) => n.kind === kind).length
  return {
    waypoints: k('waypoint'),
    tools: k('tool'),
    blocked: k('blocked'),
    errors: k('error'),
  }
}

/**
 * The One Number Rule (DESIGN.md): a step's number is the 1-based order of its final
 * node (waypoint or error) by created_at; the root, tool and blocked nodes have none.
 * The chart, the path trail and the panel must all use this function.
 */
export function stepNumbers(nodes: GraphNode[]): Map<string, number> {
  // A step ends in exactly one waypoint or error node, so those are numbered, by created_at
  // (stable on ties), the same order latestWaypointId uses.
  const ends = nodes
    .map((n, i) => ({ n, i }))
    .filter(({ n }) => n.kind === 'waypoint' || n.kind === 'error')
    .sort((a, b) =>
      a.n.created_at < b.n.created_at ? -1 : a.n.created_at > b.n.created_at ? 1 : a.i - b.i,
    )
  const out = new Map<string, number>()
  for (const { n } of ends) out.set(n.id, out.size + 1)
  return out
}

export function toElements(nodes: GraphNode[], opts: ToElementsOptions = {}): ElementDefinition[] {
  const ids = new Set(nodes.map((n) => n.id))
  const currentId =
    opts.selectedId && ids.has(opts.selectedId) ? opts.selectedId : latestWaypointId(nodes)
  const route = currentId ? routeTo(nodes, currentId) : new Set<string>()
  const weight = waypointDescendants(nodes)
  const numbers = stepNumbers(nodes)
  const active = activeByNode([
    ...(opts.activeStep ? [opts.activeStep] : []),
    ...(opts.activeSteps ?? []),
  ])
  // Policy-blocked commands per step, shown on the step's final waypoint ("N blocked").
  const blockedByStep = new Map<string, number>()
  for (const n of nodes) {
    if (n.kind === 'blocked' && n.step_id) {
      blockedByStep.set(n.step_id, (blockedByStep.get(n.step_id) ?? 0) + 1)
    }
  }
  const out: ElementDefinition[] = []
  for (const n of nodes) {
    const on = route.has(n.id)
    const classes: string[] = [n.kind, on ? 'route' : 'off']
    if (n.id === currentId) classes.push('current')
    const num = numbers.get(n.id) ?? null
    let title = n.kind === 'waypoint' || n.kind === 'root' ? nodeTitle(n) : ''
    if (n.kind === 'error') title = 'Step failed\nStill steerable'
    let label = num !== null ? `${num}\u2002${title}` : title
    const blockedCount = n.kind === 'waypoint' && n.step_id ? blockedByStep.get(n.step_id) : 0
    if (blockedCount) label = `${label}\n${blockedCount} blocked`
    const status = active.get(n.id)
    if (status === 'running') classes.push('pulse')
    if (status === 'queued') {
      classes.push('queued')
      label = label ? `${label}\nQueued` : 'Queued'
    }
    const radius =
      n.kind === 'root'
        ? 15
        : n.kind === 'waypoint'
          ? waypointRadius(weight.get(n.id) ?? 0)
          : n.kind === 'error'
            ? ERROR_R
            : n.kind === 'blocked'
              ? BLOCKED_R
              : on
                ? DOT_R_ROUTE
                : DOT_R
    out.push({
      group: 'nodes',
      data: { id: n.id, label, kind: n.kind, size: radius * 2, step: num },
      classes: classes.join(' '),
    })
  }
  const kindOf = new Map(nodes.map((n) => [n.id, n.kind]))
  for (const n of nodes) {
    if (!n.parent_id || !ids.has(n.parent_id)) continue
    const cls = route.has(n.id) && route.has(n.parent_id) ? 'route' : 'off'
    out.push({
      group: 'edges',
      data: { id: `e-${n.id}`, source: n.parent_id, target: n.id },
      classes: kindOf.get(n.id) === 'error' ? `${cls} err` : cls,
    })
  }
  return out
}
