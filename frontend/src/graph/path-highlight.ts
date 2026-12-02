/**
 * The route to a node. The graph is a tree: waypoint -> tool/blocked dots -> next waypoint.
 * A tool or blocked node is a "dot" on the branch between two waypoints, so the dots that lie on
 * the edges of the path are exactly the tool/blocked nodes among the node's ancestors. They belong
 * to the step that produced the next waypoint on the path; dots hanging off a path waypoint that
 * lead elsewhere (siblings, or calls of a later step) are not on the route.
 */
export interface RouteNode {
  id: string
  parent_id: string | null
}

/** Ids of the node, all its ancestors up to the root, and so the dots on the path's edges.
 *  Unknown id gives an empty set. Cycle-safe. */
export function routeTo(nodes: RouteNode[], id: string): Set<string> {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const route = new Set<string>()
  let cur = byId.get(id)
  while (cur && !route.has(cur.id)) {
    route.add(cur.id)
    cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
  }
  return route
}
