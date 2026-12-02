import type { ReactElement } from 'react'
import type { GraphNode } from '../graph/to-elements'
import { callResult, callTarget } from './path'

/** "." (the repo root) reads as "/" so the column never shows a stray dot. */
function targetLabel(c: GraphNode): string {
  const t = callTarget(c)
  return t === '.' || t === './' ? '/' : t
}

/** "Route of this step": one row per tool call, cobalt bullets (the calls lie on the active route). */
export function RouteList({
  calls,
  onSelect,
}: {
  calls: GraphNode[]
  onSelect?: ((id: string) => void) | undefined
}): ReactElement | null {
  if (calls.length === 0) return null
  return (
    <>
      <h2>Route of this step</h2>
      <ul className="route-list">
        {calls.map((c) => (
          <li key={c.id} className={c.kind === 'blocked' ? 'blk' : undefined}>
            {c.kind === 'blocked' ? (
              <span className="b" role="img" aria-label="blocked" />
            ) : (
              <span className="d" />
            )}
            <span className="r">{c.tool?.name ?? 'shell'}</span>
            {onSelect ? (
              <button type="button" className="link" onClick={() => onSelect(c.id)}>
                <code>{targetLabel(c)}</code>
              </button>
            ) : (
              <code>{targetLabel(c)}</code>
            )}
            <span className="r">{callResult(c)}</span>
          </li>
        ))}
      </ul>
    </>
  )
}
