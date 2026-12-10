import type { ReactElement } from 'react'
import type { TrailRow } from './path'

const ROW_H = 22
const HALF = ROW_H / 2

export function PathTrail({
  rows,
  onSelect,
}: {
  rows: TrailRow[]
  onSelect?: ((id: string) => void) | undefined
}): ReactElement {
  const lastCentre = HALF + Math.max(0, rows.length - 1) * ROW_H
  const height = lastCentre + HALF
  return (
    <ol className="trail" aria-label="Path from the start">
      <svg
        className="trail-line"
        width="12"
        height={height}
        viewBox={`0 0 12 ${height}`}
        aria-hidden="true"
      >
        <line x1="6" y1={HALF} x2="6" y2={lastCentre} />
      </svg>
      {rows.map((r) => (
        <li
          key={r.id}
          className={r.current ? 'cur' : undefined}
          aria-current={r.current ? 'step' : undefined}
        >
          <span className={r.kind === 'intake' ? 'pt intake' : 'pt'} />
          <span className="num">{r.step ?? ''}</span>
          {r.current || !onSelect ? (
            <span className="t">{r.title}</span>
          ) : (
            <button type="button" className="t link" onClick={() => onSelect(r.id)}>
              {r.title}
            </button>
          )}
          <span className="w">{r.verb}</span>
        </li>
      ))}
    </ol>
  )
}
