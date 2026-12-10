import { isDrawnKind, type GraphNode } from './to-elements'

export interface Placed {
  id: string
  kind: GraphNode['kind']
  x: number
  y: number
}

/** fcose `fixedNodeConstraint` entries that keep already-placed nodes where they are. */
export function fixedNodeConstraint(
  placed: Placed[],
): { nodeId: string; position: { x: number; y: number } }[] {
  return placed
    .filter((p) => isDrawnKind(p.kind))
    .map((p) => ({ nodeId: p.id, position: { x: p.x, y: p.y } }))
}

/** False when the user prefers reduced motion: the pulse is then a static highlight. */
export function pulseAllowed(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return true
  return !window.matchMedia('(prefers-reduced-motion: reduce)').matches
}
