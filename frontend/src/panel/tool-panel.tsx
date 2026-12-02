import type { ReactElement } from 'react'
import type { GraphNode } from '../graph/to-elements'
import { formatTime } from './path'

const Slash = (): ReactElement => (
  <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true" className="slash">
    <circle cx="6" cy="6" r="4.3" />
    <line x1="3.4" y1="8.6" x2="8.6" y2="3.4" />
  </svg>
)

export function ToolPanel({ node, time }: { node: GraphNode; time?: string }): ReactElement {
  const t = node.tool
  const b = node.blocked
  const when = time ?? formatTime(node.created_at)
  return (
    <div className="panel-body tool-panel">
      <h1>{node.kind === 'blocked' ? 'Blocked command' : (t?.name ?? 'Tool')}</h1>
      <div className="meta">
        <span>{node.kind === 'blocked' ? 'Blocked' : 'Tool call'}</span>
        {when ? <span className="num">{when}</span> : null}
      </div>
      {node.kind === 'blocked' ? (
        <p role="note" className="steerline">
          This command was blocked and did not run.
        </p>
      ) : null}
      {b ? (
        <>
          <h2>Command</h2>
          <div className="cmd">
            <Slash />
            <span>{b.command}</span>
          </div>
          <dl className="facts">
            <dt>Why blocked</dt>
            <dd>{b.reason}</dd>
            {b.why ? (
              <>
                <dt>Crew&apos;s reason</dt>
                <dd>{b.why}</dd>
              </>
            ) : null}
          </dl>
        </>
      ) : null}
      {t ? (
        <>
          <h2>Arguments</h2>
          <pre className="tool-output">{JSON.stringify(t.args, null, 2)}</pre>
          {node.kind === 'tool' ? (
            <>
              <h2>Output</h2>
              <pre className="tool-output" data-testid="tool-output">
                {t.output}
              </pre>
            </>
          ) : null}
          {t.exit_code !== null && t.exit_code !== undefined ? (
            <p className="num">Exit code: {t.exit_code}</p>
          ) : null}
        </>
      ) : null}
    </div>
  )
}
