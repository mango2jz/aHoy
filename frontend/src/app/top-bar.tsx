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

/** `owner/repo @ short sha`, pinned to the session's commit. */
export function RepoCrumb({
  repo,
  sha,
  branch,
}: {
  repo: string
  sha: string
  branch: string
}): ReactElement {
  return (
    <span className="repo">
      <b>{repo}</b>
      <code title={`Pinned to commit ${sha} (from ${branch})`}>@ {sha.slice(0, 7)}</code>
    </span>
  )
}

/** Always on: every step sends its context to Google (DESIGN.md "Remote badge"). */
export function RemoteBadge(): ReactElement {
  return (
    <span className="remote" title="Everything in the context is sent to Google.">
      <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
        <path d="M4.5 12.5h7a3 3 0 0 0 .4-5.97A4.25 4.25 0 0 0 3.7 7.6 2.5 2.5 0 0 0 4.5 12.5Z" />
        <path d="M8 11V7.2M6.3 8.8 8 7.1l1.7 1.7" />
      </svg>
      Remote: <strong>Gemini</strong>
    </span>
  )
}
