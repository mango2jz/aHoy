import { lazy, Suspense, useMemo, type ReactElement } from 'react'
import { ErrorBoundary } from '../app/error-boundary'
import type { GraphNode } from '../graph/to-elements'
import { buildPath, formatTime, modeLabel } from './path'
import { PathTrail } from './path-trail'
import { RouteList } from './route-list'
import { ToolPanel } from './tool-panel'

const loadWaypoint = () =>
  lazy(() => import('./waypoint-panel').then((m) => ({ default: m.WaypointPanel })))
let WaypointPanel = loadWaypoint()

export function SidePanel({
  sessionId,
  node,
  repo,
  sha,
  nodes = [],
  onSelect,
  steering = null,
}: {
  sessionId: string
  node: GraphNode | null
  repo: string
  sha: string
  /** All session nodes: the trail and the step's tool calls are built from them. */
  nodes?: GraphNode[]
  onSelect?: (id: string) => void
  /** Set while the steering wheel is open on a node. */
  steering?: { step: number | null } | null
}): ReactElement {
  const path = useMemo(() => (node ? buildPath(nodes, node) : null), [nodes, node])
  const meta = node
    ? {
        step: path?.step ?? null,
        mode: node.mode ?? null,
        time: formatTime(node.created_at),
        calls: path?.calls ?? [],
      }
    : null
  return (
    <aside className="panel" aria-label="Selected node">
      {/* Focusable so keyboard users can scroll it (and Esc can close the narrow sheet). */}
      <div className="scroll" tabIndex={0}>
        {path && path.rows.length > 1 ? <PathTrail rows={path.rows} onSelect={onSelect} /> : null}
        {!node || !meta ? (
          <p className="quiet">Select a node.</p>
        ) : node.kind === 'waypoint' && node.waypoint ? (
          <ErrorBoundary
            resetKey={node.id}
            onRetry={() => {
              WaypointPanel = loadWaypoint()
            }}
          >
            <Suspense fallback={<p role="status">Loading…</p>}>
              <WaypointPanel
                key={node.id}
                sessionId={sessionId}
                waypoint={node.waypoint}
                step={meta.step}
                mode={meta.mode}
                time={meta.time}
                calls={meta.calls}
                onSelect={onSelect}
              />
            </Suspense>
          </ErrorBoundary>
        ) : node.kind === 'tool' || node.kind === 'blocked' ? (
          <ToolPanel node={node} time={meta.time} />
        ) : node.kind === 'error' ? (
          <div className="panel-body">
            <h1>
              <span className="gl">
                <svg viewBox="0 0 22 22" width="18" height="18" aria-hidden="true">
                  <circle cx="11" cy="11" r="9" className="err-disc" />
                  <line x1="11" y1="6.5" x2="11" y2="12" className="err-bang" />
                  <circle cx="11" cy="15.2" r="1.1" className="err-pip" />
                </svg>
              </span>
              Step failed
            </h1>
            <div className="meta">
              <span className="err">Error</span>
              {meta.mode ? <span className="mode">{modeLabel(meta.mode)}</span> : null}
              {meta.time ? <span className="num">{meta.time}</span> : null}
            </div>
            <div className="prose">
              <p role="alert">{node.error ?? 'Something went wrong.'}</p>
            </div>
            <RouteList calls={meta.calls} onSelect={onSelect} />
          </div>
        ) : (
          <div className="panel-body">
            <h1>Start</h1>
            <div className="prose">
              <p>
                {repo} @ {sha}
              </p>
            </div>
          </div>
        )}
      </div>
      <div className="foot">
        {steering ? (
          <>
            {steering.step !== null ? (
              <>
                Steering step <span className="num">{steering.step}</span>
              </>
            ) : (
              'Steering'
            )}
            {' · '}Arrow keys pick a direction, Enter steers, Esc cancels.
          </>
        ) : (
          <>
            The next step sees only this path. To steer, hold a node or press <kbd>Space</kbd>.
          </>
        )}
      </div>
    </aside>
  )
}
