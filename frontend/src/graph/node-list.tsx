import type { ReactElement } from 'react'
import { nodeTitle, type GraphNode } from './to-elements'

/** Collapsible, keyboard-reachable list mirroring the canvas; status updates are announced. */
export function NodeList({
  nodes,
  status,
  toolStarted,
  selectedId,
  onSelect,
}: {
  nodes: GraphNode[]
  status: string | null
  toolStarted: string | null
  selectedId?: string | null
  onSelect?: (id: string) => void
}): ReactElement {
  return (
    <div className="node-list">
      <div className="sr-only" aria-live="polite">
        {status ? <p data-testid="step-status">Step {status}</p> : null}
        {toolStarted ? <p>Running {toolStarted}</p> : null}
      </div>
      <details>
        <summary>Nodes ({nodes.length})</summary>
        <ul aria-label="Graph nodes">
          {nodes.map((n) => (
            <li key={n.id} data-kind={n.kind}>
              <button
                type="button"
                aria-current={n.id === selectedId ? 'true' : undefined}
                onClick={() => onSelect?.(n.id)}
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
