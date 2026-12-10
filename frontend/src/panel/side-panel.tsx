import { lazy, Suspense, useMemo, useState, type ReactElement, type ReactNode } from 'react'
import { ErrorBoundary } from '../app/error-boundary'
import type { GraphNode } from '../graph/to-elements'
import { buildPath, formatTime } from './path'
import { PathTrail } from './path-trail'
import { ToolPanel } from './tool-panel'
import { IntakePanel } from '../intake/intake-panel'
import { TextViewer, type DocRef } from './text-viewer'
import type { SessionOut } from '../home/session-list'
import type { SteerChoice } from '../wheel/wedges'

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
  notices = null,
  sourceKind = 'github_repo',
  intakeEditable = false,
  intakeSubmitted = false,
  onIntakeStarted,
  map = null,
  onSteer,
  explainBackFor = null,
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
  /** Failure notices of the selected node's anchor, shown at the top of the panel. */
  notices?: ReactNode
  sourceKind?: SessionOut['source_kind']
  intakeEditable?: boolean
  intakeSubmitted?: boolean
  onIntakeStarted?: (stepId: string) => void
  map?: ReactNode
  /** Steers a child of the given node from the panel (quiz answers, Explain it back). */
  onSteer?: ((nodeId: string, body: SteerChoice) => void) | undefined
  /** The waypoint whose Explain it back form is open, chosen on the wheel. */
  explainBackFor?: string | null
}): ReactElement {
  const [documentRef, setDocumentRef] = useState<{ node: GraphNode; ref: DocRef } | null>(null)
  const openedDoc = documentRef?.node.id === node?.id ? documentRef?.ref : undefined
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
        {notices}
        {path && path.rows.length > 1 ? <PathTrail rows={path.rows} onSelect={onSelect} /> : null}
        {map ? (
          map
        ) : openedDoc ? (
          <TextViewer
            key={`${openedDoc.section_id}:${openedDoc.start_par}:${openedDoc.end_par}:${openedDoc.quote}`}
            id={sessionId}
            citation={openedDoc}
            link={sourceKind === 'web_url'}
            onClose={() => setDocumentRef(null)}
          />
        ) : !node || !meta ? (
          <p className="quiet">Select a node.</p>
        ) : node.kind === 'intake' && node.intake ? (
          <IntakePanel
            key={node.id}
            id={sessionId}
            nodeId={node.id}
            intake={node.intake}
            editable={intakeEditable}
            submitted={intakeSubmitted}
            onStarted={onIntakeStarted ?? (() => undefined)}
          />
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
                onSteer={onSteer ? (body: SteerChoice) => onSteer(node.id, body) : undefined}
                explainBack={explainBackFor === node.id}
                onOpenDocRef={
                  sourceKind === 'github_repo'
                    ? undefined
                    : (ref: DocRef) => {
                        if (ref.valid) setDocumentRef({ node, ref })
                      }
                }
              />
            </Suspense>
          </ErrorBoundary>
        ) : node.kind === 'tool' || node.kind === 'blocked' ? (
          <ToolPanel node={node} time={meta.time} />
        ) : node.kind === 'error' ? null : (
          <div className="panel-body">
            <h1>Start</h1>
            <div className="prose">
              <p>{sha ? `${repo} @ ${sha}` : repo}</p>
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
            The next step sees only this path. To steer, hold a waypoint or press <kbd>Space</kbd>.
          </>
        )}
      </div>
    </aside>
  )
}
