import type { ReactElement } from 'react'
import type { TrailRow } from './path'

const ROW_H = 22
const BEAD_PITCH = 7.5
const HALF = ROW_H / 2

/** Distance between two row centres: grows with the calls so a segment's length reads as its count. */
function pitch(beads: number): number {
  return beads === 0 ? 30 : Math.max(30, 27 + BEAD_PITCH * (beads - 1))
}

export function PathTrail({
  rows,
  onSelect,
}: {
  rows: TrailRow[]
  onSelect?: ((id: string) => void) | undefined
}): ReactElement {
  const centres: number[] = []
  rows.forEach((r, i) => {
    centres.push(i === 0 ? HALF : centres[i - 1]! + pitch(r.beads.length))
  })
  const height = centres[centres.length - 1]! + HALF
  const beads: { y: number; blocked: boolean }[] = []
  rows.forEach((r, i) => {
    if (i === 0) return
    const n = r.beads.length
    const mid = (centres[i - 1]! + centres[i]!) / 2
    r.beads.forEach((b, j) =>
      beads.push({ y: mid + (j - (n - 1) / 2) * BEAD_PITCH, blocked: b === 'blocked' }),
    )
  })
  return (
    <ol className="trail" aria-label="Path from the start, with tool calls between waypoints">
      <svg
        className="trail-line"
        width="12"
        height={height}
        viewBox={`0 0 12 ${height}`}
        aria-hidden="true"
      >
        <line x1="6" y1={centres[0]} x2="6" y2={centres[centres.length - 1]} />
        {beads.map((b, i) =>
          b.blocked ? (
            <circle key={i} className="bead-blocked" cx="6" cy={b.y} r="3.2" />
          ) : (
            <circle key={i} cx="6" cy={b.y} r="2.3" />
          ),
        )}
      </svg>
      {rows.map((r, i) => (
        <li
          key={r.id}
          className={`${r.current ? 'cur' : ''}${r.kind === 'error' ? ' err' : ''}`.trim()}
          aria-current={r.current ? 'step' : undefined}
          style={{ marginTop: i === 0 ? 0 : pitch(r.beads.length) - ROW_H }}
        >
          <span className="pt" />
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
