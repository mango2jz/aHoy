import type { ReactElement } from 'react'

/** The view-only bar a non-owner sees (main.html `.vbar`). */
export function ViewerBar({ owner }: { owner: string }): ReactElement {
  return (
    <div className="vbar" role="status">
      <span className="viewonly">
        <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M1.6 8S4 3.6 8 3.6 14.4 8 14.4 8 12 12.4 8 12.4 1.6 8 1.6 8Z" />
          <circle cx="8" cy="8" r="2" />
        </svg>
        View only
      </span>
      <span className="av-sm" aria-hidden="true">
        {owner.slice(0, 2).toUpperCase()}
      </span>
      <span className="by">Shared by {owner}</span>
    </div>
  )
}
