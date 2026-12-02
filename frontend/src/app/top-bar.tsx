import type { ReactElement, ReactNode } from 'react'

/** The 48px sheet bar: wordmark, optional crumb, then the right-hand group after a spacer. */
export function TopBar({
  crumb,
  children,
}: {
  crumb?: ReactNode
  children?: ReactNode
}): ReactElement {
  return (
    <header className="top">
      <a className="mark" href="/">
        aHoy
      </a>
      {crumb}
      <span className="spacer" />
      {children}
    </header>
  )
}
