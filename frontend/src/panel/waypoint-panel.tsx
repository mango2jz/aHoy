import { lazy, Suspense, useState, type ReactElement, type ReactNode } from 'react'
import { ErrorBoundary } from '../app/error-boundary'
import type { components } from '../api/schema'
import { Markdown } from '../app/markdown'
import type { GraphNode } from '../graph/to-elements'
import { modeLabel } from './path'
import { RouteList } from './route-list'
import type { Cite } from './code-viewer'
import type { SteerChoice } from '../wheel/wedges'
import { ExplainBackForm, QuizForm } from './quiz-form'
import { Verdicts } from './verdicts'

const loadViewer = () => lazy(() => import('./code-viewer'))
let CodeViewer = loadViewer()

type Waypoint = NonNullable<components['schemas']['GraphNode']['waypoint']>
type CodeRef = components['schemas']['CodeRef']
type DocRef = components['schemas']['DocRef']

type Basis = components['schemas']['KeyPoint']['basis']

const BASIS_LABEL: Record<Basis, string> = {
  source_verified: 'in source',
  source_unverified: 'in source · not verified',
  inference: "model's inference",
}

// A check, a warning triangle and an open diamond (DESIGN.md "Key-point basis badges").
const BASIS_GLYPH: Record<Basis, ReactElement> = {
  source_verified: <path d="M3.5 8.4 6.6 11.4 12.5 4.8" />,
  source_unverified: (
    <>
      <path d="M8 2.4 14.2 13H1.8Z" />
      <path d="M8 6.6v3.2" />
      <circle cx="8" cy="11.4" r=".5" />
    </>
  ),
  inference: <path d="M8 2.5 13.5 8 8 13.5 2.5 8Z" />,
}

/** The key point's basis: glyph and label in the same ink-2 caption. */
function BasisBadge({ basis }: { basis: Basis }): ReactElement {
  return (
    <span className="basis">
      <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
        {BASIS_GLYPH[basis]}
      </svg>
      {BASIS_LABEL[basis]}
    </span>
  )
}

const isCode = (r: CodeRef | DocRef): r is CodeRef => r.kind === 'code'

/** The ⚠ mark of a reference the harness could not find in the source. */
function Flag({ title }: { title: string }): ReactElement {
  return (
    <span className="warn" title={title} role="img" aria-label="Reference not found">
      <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
        <path d="M8 2.4 14.2 13H1.8Z" />
        <path d="M8 6.6v3.2" />
        <circle cx="8" cy="11.4" r=".5" />
      </svg>
    </span>
  )
}

const FileIcon = (): ReactElement => (
  <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
    <path d="M4 1.8h5.3L12.5 5v9.2H4Z" />
    <path d="M9.2 1.8V5h3.3" />
  </svg>
)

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
  onOpenDocRef,
  onSteer,
  explainBack = false,
}: {
  sessionId: string
  waypoint: Waypoint
  step?: number | null
  mode?: string | null
  time?: string
  calls?: GraphNode[]
  onSelect?: ((id: string) => void) | undefined
  onOpenDocRef?: ((ref: DocRef) => void) | undefined
  onSteer?: ((body: SteerChoice) => void) | undefined
  explainBack?: boolean
}): ReactElement {
  const [open, setOpen] = useState<Cite | null>(null)
  const blocked = calls.filter((c) => c.kind === 'blocked').length
  const codeRefs = w.refs.filter(isCode)
  const docRefs = w.refs.filter((r): r is DocRef => !isCode(r))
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
      {explainBack && onSteer ? <ExplainBackForm onSteer={onSteer} /> : null}
      {w.key_points.length > 0 ? (
        <>
          <h2>Key points</h2>
          <ul className="kp">
            {w.key_points.map((p, i) => (
              <li key={i}>
                <Markdown text={p.text} />
                <BasisBadge basis={p.basis} />
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <PointList title="Assumptions" points={w.assumptions} />
      <PointList title="Open questions" points={w.open_questions} />
      {'quiz' in w && w.quiz.length ? <QuizForm questions={w.quiz} onSteer={onSteer} /> : null}
      {'verdicts' in w && w.verdicts.length ? <Verdicts verdicts={w.verdicts} /> : null}
      {codeRefs.length > 0 ? (
        <>
          <h2>Cited code</h2>
          <ul className="refs code-refs" aria-label="Code references">
            {codeRefs.map((r, i) => {
              const label = `${r.path}:${r.start_line}-${r.end_line}`
              return r.valid === false ? (
                <li key={i} className="bad">
                  <Flag title="This reference could not be found in the repo" />
                  <code>{label}</code>
                  <span>Not in file. Flagged.</span>
                </li>
              ) : (
                <li key={i}>
                  <FileIcon />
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
      {docRefs.length > 0 ? (
        <>
          <h2>Cited passages</h2>
          <ul className="refs doc-refs" aria-label="Document references">
            {docRefs.map((r, i) => {
              const label = (
                <>
                  §{r.section_id} ¶
                  <span className="num">
                    {r.start_par}–{r.end_par}
                  </span>
                </>
              )
              return (
                <li key={i} className={r.valid === false ? 'bad' : undefined}>
                  {r.valid === false ? (
                    <Flag title="This passage could not be found in the source" />
                  ) : (
                    <FileIcon />
                  )}
                  {r.valid !== false && onOpenDocRef ? (
                    <button type="button" className="ref-btn" onClick={() => onOpenDocRef(r)}>
                      {label}
                    </button>
                  ) : (
                    <code>{label}</code>
                  )}
                  <span>
                    “{r.quote}”{r.valid === false ? ' Not in source. Flagged.' : ` ${r.note}`}
                  </span>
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

function PointList({ title, points }: { title: string; points: string[] }) {
  if (!points.length) return null
  return (
    <>
      <h2>{title}</h2>
      <ul className="kp">
        {points.map((point, index) => (
          <li key={index}>
            <Markdown text={point} />
          </li>
        ))}
      </ul>
    </>
  )
}
