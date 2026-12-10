import type { ReactElement } from 'react'

export interface FigureCounts {
  waypoints: number
}

/** The chart's key (DESIGN.md "Figure Key and Insets"): letter, then each mark's glyph with its count. */
export function FigureKey({ counts }: { counts: FigureCounts }): ReactElement {
  return (
    <div className="figure-key" role="group" aria-label="Chart key and counts">
      <span className="fig">
        <span className="tab">a</span>
        <b>Session chart</b>
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <line x1="1" y1="6" x2="21" y2="6" className="k-route" strokeWidth="2.2" />
        </svg>
        Active route
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <circle cx="11" cy="6" r="5" fill="none" stroke="var(--ink-2)" />
          <circle cx="11" cy="6" r="3" className="k-disc" />
        </svg>
        Root
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <path d="M11 1l5 5-5 5-5-5Z" className="k-disc" />
        </svg>
        Intake
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <circle cx="11" cy="6" r="5" className="k-disc" />
        </svg>
        <span className="num">{counts.waypoints}</span> waypoints
      </span>
    </div>
  )
}
