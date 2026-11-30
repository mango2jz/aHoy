// Pure mapping from API graph nodes to Cytoscape element definitions.
import type { ElementDefinition } from 'cytoscape'
import type { components } from '../api/schema'

export type GraphNode = components['schemas']['GraphNode']

export interface ActiveStep {
  /** The node being steered (the root for the Overview). */
  nodeId: string
  status: 'queued' | 'running'
}

export interface ToElementsOptions {
  selectedId?: string | null | undefined
  activeStep?: ActiveStep | null | undefined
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

/** Ids of the node and all its ancestors. */
export function rootPath(nodes: GraphNode[], id: string): Set<string> {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const path = new Set<string>()
  let cur = byId.get(id)
  while (cur && !path.has(cur.id)) {
    path.add(cur.id)
    cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
  }
  return path
}

export function toElements(nodes: GraphNode[], opts: ToElementsOptions = {}): ElementDefinition[] {
  const ids = new Set(nodes.map((n) => n.id))
  const path = opts.selectedId && ids.has(opts.selectedId) ? rootPath(nodes, opts.selectedId) : null
  const out: ElementDefinition[] = []
  for (const n of nodes) {
    const classes: string[] = [n.kind]
    if (path) classes.push(path.has(n.id) ? 'on-path' : 'dimmed')
    let label = n.kind === 'waypoint' ? nodeTitle(n) : ''
    const active = opts.activeStep?.nodeId === n.id ? opts.activeStep : null
    if (active?.status === 'running') classes.push('pulse')
    if (active?.status === 'queued') {
      classes.push('queued')
      label = label ? `${label}\nQueued` : 'Queued'
    }
    out.push({
      group: 'nodes',
      data: { id: n.id, label, kind: n.kind },
      classes: classes.join(' '),
    })
  }
  for (const n of nodes) {
    if (!n.parent_id || !ids.has(n.parent_id)) continue
    const dim = path && !(path.has(n.id) && path.has(n.parent_id))
    out.push({
      group: 'edges',
      data: { id: `e-${n.id}`, source: n.parent_id, target: n.id },
      classes: path ? (dim ? 'dimmed' : 'on-path') : '',
    })
  }
  return out
}
