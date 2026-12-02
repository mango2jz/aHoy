// The route to a selected node, built from the session nodes the panel is given.
import { stepNumbers, type GraphNode } from '../graph/to-elements'

export interface TrailRow {
  id: string
  /** Waypoints only (One Number Rule: from stepNumbers). Root and errors have none. */
  step: number | null
  title: string
  kind: GraphNode['kind']
  verb: string
  /** Tool calls on the segment above this row; blocked ones are drawn as slate beads. */
  beads: ('tool' | 'blocked')[]
  current: boolean
}

export interface PanelPath {
  rows: TrailRow[]
  /** Tool calls of the selected node's own step, in order. */
  calls: GraphNode[]
  step: number | null
}

function verbOf(n: GraphNode): string {
  if (n.kind === 'root') return 'root'
  const w = n.steer?.wedge
  if (!w) return ''
  const s = w.replace(/_/g, ' ')
  return s.charAt(0).toUpperCase() + s.slice(1)
}

function titleOf(n: GraphNode): string {
  if (n.kind === 'root') return 'Start'
  if (n.kind === 'waypoint') return n.waypoint?.title ?? 'Waypoint'
  if (n.kind === 'error') return 'Step failed'
  return n.tool?.name ?? 'tool'
}

export function buildPath(nodes: GraphNode[], node: GraphNode): PanelPath {
  const all = nodes.some((n) => n.id === node.id) ? nodes : [...nodes, node]
  const byId = new Map(all.map((n) => [n.id, n]))
  const numbers = stepNumbers(all)
  const chain: GraphNode[] = []
  const seen = new Set<string>()
  for (let cur: GraphNode | undefined = node; cur && !seen.has(cur.id);) {
    seen.add(cur.id)
    chain.unshift(cur)
    cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
  }
  const isDot = (n: GraphNode): boolean => n.kind === 'tool' || n.kind === 'blocked'
  const rows: TrailRow[] = []
  let pending: ('tool' | 'blocked')[] = []
  for (const n of chain) {
    if (isDot(n)) {
      if (n.id !== node.id) pending.push(n.kind as 'tool' | 'blocked')
      continue
    }
    rows.push({
      id: n.id,
      step: numbers.get(n.id) ?? null,
      title: titleOf(n),
      kind: n.kind,
      verb: verbOf(n),
      beads: pending,
      current: false,
    })
    pending = []
  }
  const last = rows[rows.length - 1]
  if (last) last.current = true

  const calls: GraphNode[] = []
  for (let i = chain.length - 1; i >= 0; i--) {
    const n = chain[i]!
    if (isDot(n)) calls.unshift(n)
    else if (n.id !== node.id) break
  }
  return { rows, calls, step: numbers.get(node.id) ?? null }
}

/** The one-line gist of a tool call: its path, pattern or command. */
export function callTarget(n: GraphNode): string {
  if (n.blocked) return n.blocked.command
  const args = n.tool?.args ?? {}
  for (const k of ['path', 'pattern', 'query', 'command']) {
    const v = args[k]
    if (typeof v === 'string') return v
  }
  const first = Object.values(args).find((v) => typeof v === 'string')
  return typeof first === 'string' ? first : ''
}

export function callResult(n: GraphNode): string {
  if (n.kind === 'blocked') return 'blocked'
  const t = n.tool
  if (!t) return ''
  if (t.name === 'shell') return t.exit_code == null ? '' : `exit ${t.exit_code}`
  const lines = t.output === '' ? 0 : t.output.split('\n').length
  return `${lines} ${lines === 1 ? 'line' : 'lines'}`
}

export function formatTime(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime())
    ? ''
    : d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
}

export function modeLabel(mode: string): string {
  return mode === 'read_only' ? 'Read-only' : mode.charAt(0).toUpperCase() + mode.slice(1)
}
