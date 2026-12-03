import { lazy, Suspense, useState, type ReactElement, type ReactNode } from 'react'
import { ErrorBoundary } from '../app/error-boundary'
import type { components } from '../api/schema'
import { Markdown } from '../app/markdown'
import type { GraphNode } from '../graph/to-elements'
import { modeLabel } from './path'
import { RouteList } from './route-list'
import type { Cite } from './code-viewer'

const loadViewer = () => lazy(() => import('./code-viewer'))
let CodeViewer = loadViewer()

type Waypoint = components['schemas']['Waypoint']

/** Titles may carry `code` spans; they render as inline code in the headline. */
function headline(title: string): ReactNode[] {
  return title
    .split(/`([^`]+)`/)
    .map((part, i) => (i % 2 === 1 ? <code key={i}>{part}</code> : part))
}

export function WaypointPanel({
  sessionId,
  waypoint: w,
  step = null,
  mode = null,
  time = '',
  calls = [],
  onSelect,
}: {
  sessionId: string
  waypoint: Waypoint
  step?: number | null
  mode?: string | null
  time?: string
  calls?: GraphNode[]
  onSelect?: ((id: string) => void) | undefined
}): ReactElement {
  const [open, setOpen] = useState<Cite | null>(null)
  const blocked = calls.filter((c) => c.kind === 'blocked').length
  return (
    <div className="panel-body waypoint-panel">
      <h1>{headline(w.title)}</h1>
      <div className="meta">
        {step !== null ? (
          <span>
            Step <span className="num">{step}</span>
          </span>
        ) : null}
        {mode ? (
          <span>
            Mode <span className="mode">{modeLabel(mode)}</span>
          </span>
        ) : null}
        {calls.length > 0 ? (
          <span>
            <span className="num">{calls.length}</span> tool {calls.length === 1 ? 'call' : 'calls'}
          </span>
        ) : null}
        {blocked > 0 ? (
          <span className="badge-blocked">
            <svg viewBox="0 0 10 10" aria-hidden="true">
              <circle cx="5" cy="5" r="3.6" />
              <line x1="2.6" y1="7.4" x2="7.4" y2="2.6" />
            </svg>
            <span>
              <span className="num">{blocked}</span> blocked
            </span>
          </span>
        ) : null}
        <span className="conf">{w.confidence} confidence</span>
        {time ? <span className="num">{time}</span> : null}
      </div>
      <div className="prose">
        <Markdown text={w.summary} />
      </div>
      {w.key_points.length > 0 ? (
        <>
          <h2>Key points</h2>
          <ul className="kp">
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
          <h2>Cited code</h2>
          <ul className="refs code-refs" aria-label="Code references">
            {w.code_refs.map((r, i) => {
              const label = `${r.path}:${r.start_line}-${r.end_line}`
              return r.valid === false ? (
                <li key={i} className="bad">
                  <span
                    className="warn"
                    title="This reference could not be found in the repo"
                    role="img"
                    aria-label="Reference not found"
                  >
                    <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
                      <path d="M8 2.4 14.2 13H1.8Z" />
                      <path d="M8 6.6v3.2" />
                      <circle cx="8" cy="11.4" r=".5" />
                    </svg>
                  </span>
                  <code>{label}</code>
                  <span>Not in file. Flagged.</span>
                </li>
              ) : (
                <li key={i}>
                  <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
                    <path d="M4 1.8h5.3L12.5 5v9.2H4Z" />
                    <path d="M9.2 1.8V5h3.3" />
                  </svg>
                  <button type="button" className="ref-btn" onClick={() => setOpen(r)}>
                    {label}
                  </button>
                  <span>{r.note}</span>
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
          <h2>Next moves</h2>
          <ul className="kp">
            {w.next_moves.map((m, i) => (
              <li key={i}>
                <strong>{m.label}</strong>: {m.instruction}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <RouteList calls={calls} onSelect={onSelect} />
    </div>
  )
}
