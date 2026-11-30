import type { ReactElement } from 'react'
import type { GraphNode } from '../graph/to-elements'

export function ToolPanel({ node }: { node: GraphNode }): ReactElement {
  const t = node.tool
  const b = node.blocked
  return (
    <div className="panel tool-panel">
      <h2>{t?.name ?? 'Tool'}</h2>
      {node.kind === 'blocked' ? (
        <p role="note">This command was blocked and did not run.</p>
      ) : null}
      {b ? (
        <>
          <h3>Command</h3>
          <pre className="tool-output">{b.command}</pre>
          <p>Reason: {b.reason}</p>
          {b.why ? <p>Why: {b.why}</p> : null}
        </>
      ) : null}
      {t ? (
        <>
          <h3>Arguments</h3>
          <pre className="tool-output">{JSON.stringify(t.args, null, 2)}</pre>
          {node.kind === 'tool' ? (
            <>
              <h3>Output</h3>
              <pre className="tool-output" data-testid="tool-output">
                {t.output}
              </pre>
            </>
          ) : null}
          {t.exit_code !== null && t.exit_code !== undefined ? (
            <p>Exit code: {t.exit_code}</p>
          ) : null}
        </>
      ) : null}
    </div>
  )
}
