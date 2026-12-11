export interface RouteNode {
  id: string
  parent_id: string | null
}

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
