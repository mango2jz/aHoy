import type { ReactElement, ReactNode } from 'react'
import { NO_COMMANDS_TIP } from './mode-switch'

export interface DocumentTitle {
  title: string
  host?: string | null | undefined
}

export function TopBar({
  crumb,
  document,
  commands,
  knowledgeMapOpen = false,
  onToggleKnowledgeMap,
  children,
}: {
  crumb?: ReactNode
  document?: DocumentTitle | undefined
  commands?: ReactNode
  knowledgeMapOpen?: boolean
  onToggleKnowledgeMap?: (() => void) | undefined
  children?: ReactNode
}): ReactElement {
  return (
    <header className="top">
      <a className="mark" href="/">
        aHoy
      </a>
      {document ? <DocumentCrumb {...document} /> : crumb}
      <span className="spacer" />
      {document ? <DocumentCommands /> : commands}
      {onToggleKnowledgeMap ? (
        <button
          type="button"
          className="btn small quiet"
          aria-expanded={knowledgeMapOpen}
          style={knowledgeMapOpen ? { fontWeight: 650, color: 'var(--ink)' } : undefined}
          onClick={onToggleKnowledgeMap}
        >
          Knowledge map
        </button>
      ) : null}
      {children}
    </header>
  )
}

function DocumentCrumb({ title, host }: DocumentTitle): ReactElement {
  return (
    <span className="repo" title={title} style={{ gap: 'var(--sp-xs)' }}>
      <b style={{ fontSize: 'var(--fs-title)', overflow: 'hidden', textOverflow: 'ellipsis' }}>
        {title}
      </b>
      {host ? <span className="quiet">· {host}</span> : null}
    </span>
  )
}

function DocumentCommands(): ReactElement {
  return (
    <div className="modes document-commands" title={NO_COMMANDS_TIP}>
      <span className="lab">Commands</span>
      <div className="seg">
        <button type="button" disabled aria-label={`Read-only. ${NO_COMMANDS_TIP}`}>
          Read-only
        </button>
      </div>
    </div>
  )
}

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
