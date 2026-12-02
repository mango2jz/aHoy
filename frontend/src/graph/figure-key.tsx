import type { ReactElement } from 'react'

export interface FigureCounts {
  waypoints: number
  tools: number
  blocked: number
  errors: number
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
          <circle cx="11" cy="6" r="3" className="k-route-dot" strokeWidth="1.5" />
        </svg>
        Active route
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <circle cx="11" cy="6" r="5" className="k-disc" />
        </svg>
        <span className="num">{counts.waypoints}</span> waypoints
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <line x1="1" y1="6" x2="21" y2="6" className="k-hair" strokeWidth="1.1" />
          <circle cx="11" cy="6" r="2.4" className="k-disc" />
        </svg>
        <span className="num">{counts.tools}</span> tool calls
      </span>
      <span>
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <circle cx="11" cy="6" r="4.3" className="k-blocked" strokeWidth="1.4" />
          <line x1="8.3" y1="8.7" x2="13.7" y2="3.3" className="k-slash" strokeWidth="1.4" />
        </svg>
        <span className="num">{counts.blocked}</span> blocked
      </span>
      <span className="err">
        <svg viewBox="0 0 22 12" aria-hidden="true">
          <circle cx="11" cy="6" r="5" className="k-err" strokeWidth="1.6" />
          <line x1="11" y1="3.4" x2="11" y2="6.6" className="k-bang" strokeWidth="1.6" />
          <circle cx="11" cy="8.6" r=".9" className="k-pip" />
        </svg>
        <span className="num">{counts.errors}</span> error
      </span>
    </div>
  )
}
