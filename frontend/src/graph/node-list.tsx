import type { ReactElement } from 'react'
import { isDrawnKind, nodeTitle, selectionAnchor, type GraphNode } from './to-elements'

/** Collapsible, keyboard-reachable list mirroring the canvas; status updates are announced. */
export function NodeList({
  nodes,
  status,
  toolStarted,
  selectedId,
  onSelect,
  onSteer,
}: {
  nodes: GraphNode[]
  status: string | null
  toolStarted: string | null
  selectedId?: string | null
  onSelect?: (id: string) => void
  /** Space on a waypoint button opens the wheel; omitted for viewers. */
  onSteer?: ((id: string, opener: HTMLElement) => void) | undefined
}): ReactElement {
  const drawn = nodes.filter((n) => isDrawnKind(n.kind))
  const currentId = selectedId ? selectionAnchor(nodes, selectedId) : null
  return (
    <div className="node-list">
      <div className="sr-only" aria-live="polite">
        {status ? <p data-testid="step-status">Step {status}</p> : null}
        {toolStarted ? <p>Running {toolStarted}</p> : null}
      </div>
      <details>
        <summary>Nodes ({drawn.length})</summary>
        <ul aria-label="Graph nodes">
          {drawn.map((n) => (
            <li key={n.id} data-kind={n.kind} data-node-id={n.id}>
              <button
                type="button"
                aria-current={n.id === currentId ? 'true' : undefined}
                onClick={() => onSelect?.(n.id)}
                onKeyDown={
                  onSteer && n.kind === 'waypoint'
                    ? (ev) => {
                        // Space steers ("To steer, hold a waypoint or press Space"); Enter still selects.
                        if (ev.key !== ' ') return
                        // Not a click, and the wheel's own keydown listener must not see this key.
                        ev.preventDefault()
                        ev.stopPropagation()
                        if (!ev.repeat) onSteer(n.id, ev.currentTarget)
                      }
                    : undefined
                }
              >
                {nodeTitle(n)}
              </button>
            </li>
          ))}
        </ul>
      </details>
    </div>
  )
}
