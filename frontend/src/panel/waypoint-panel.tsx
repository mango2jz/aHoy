import { lazy, Suspense, useState, type ReactElement } from 'react'
import { ErrorBoundary } from '../app/error-boundary'
import type { components } from '../api/schema'
import { Markdown } from '../app/markdown'
import type { Cite } from './code-viewer'

const loadViewer = () => lazy(() => import('./code-viewer'))
let CodeViewer = loadViewer()

type Waypoint = components['schemas']['Waypoint']

export function WaypointPanel({
  sessionId,
  waypoint: w,
}: {
  sessionId: string
  waypoint: Waypoint
}): ReactElement {
  const [open, setOpen] = useState<Cite | null>(null)
  return (
    <div className="panel waypoint-panel">
      <h2>{w.title}</h2>
      <p className="confidence">Confidence: {w.confidence}</p>
      <Markdown text={w.summary} />
      {w.key_points.length > 0 ? (
        <>
          <h3>Key points</h3>
          <ul>
            {w.key_points.map((p, i) => (
              <li key={i}>
                <Markdown text={p} />
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {w.code_refs.length > 0 ? (
        <>
          <h3>Code</h3>
          <ul className="code-refs">
            {w.code_refs.map((r, i) => {
              const label = `${r.path}:${r.start_line}-${r.end_line}`
              return (
                <li key={i}>
                  {r.valid === false ? (
                    <span>
                      <span
                        title="This reference could not be found in the repo"
                        role="img"
                        aria-label="Reference not found"
                      >
                        ⚠
                      </span>{' '}
                      {label}
                    </span>
                  ) : (
                    <button type="button" onClick={() => setOpen(r)}>
                      {label}
                    </button>
                  )}
                  {r.note ? <> — {r.note}</> : null}
                </li>
              )
            })}
          </ul>
        </>
      ) : null}
      {open ? (
        <ErrorBoundary
          resetKey={`${open.path}:${open.start_line}-${open.end_line}`}
          onRetry={() => {
            CodeViewer = loadViewer()
          }}
          onClose={() => setOpen(null)}
        >
          <Suspense fallback={<p role="status">Loading code…</p>}>
            <CodeViewer sessionId={sessionId} cite={open} onClose={() => setOpen(null)} />
          </Suspense>
        </ErrorBoundary>
      ) : null}
      {w.next_moves.length > 0 ? (
        <>
          <h3>Next moves</h3>
          <ul>
            {w.next_moves.map((m, i) => (
              <li key={i}>
                <strong>{m.label}</strong>: {m.instruction}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  )
}
