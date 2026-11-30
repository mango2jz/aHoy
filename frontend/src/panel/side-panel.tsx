import { lazy, Suspense, type ReactElement } from 'react'
import { ErrorBoundary } from '../app/error-boundary'
import type { GraphNode } from '../graph/to-elements'
import { ToolPanel } from './tool-panel'

const loadWaypoint = () =>
  lazy(() => import('./waypoint-panel').then((m) => ({ default: m.WaypointPanel })))
let WaypointPanel = loadWaypoint()

export function SidePanel({
  sessionId,
  node,
  repo,
  sha,
}: {
  sessionId: string
  node: GraphNode | null
  repo: string
  sha: string
}): ReactElement {
  return (
    <aside className="session-side" aria-label="Selected node">
      {!node ? (
        <p>Select a node.</p>
      ) : node.kind === 'waypoint' && node.waypoint ? (
        <ErrorBoundary
          resetKey={node.id}
          onRetry={() => {
            WaypointPanel = loadWaypoint()
          }}
        >
          <Suspense fallback={<p role="status">Loading…</p>}>
            <WaypointPanel key={node.id} sessionId={sessionId} waypoint={node.waypoint} />
          </Suspense>
        </ErrorBoundary>
      ) : node.kind === 'tool' || node.kind === 'blocked' ? (
        <ToolPanel node={node} />
      ) : node.kind === 'error' ? (
        <div className="panel">
          <h2>Error</h2>
          <p role="alert">{node.error ?? 'Something went wrong.'}</p>
        </div>
      ) : (
        <div className="panel">
          <h2>Start</h2>
          <p>
            {repo} @ {sha}
          </p>
        </div>
      )}
    </aside>
  )
}
