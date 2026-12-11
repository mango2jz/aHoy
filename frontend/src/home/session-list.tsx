import type { ReactElement } from 'react'
import type { components } from '../api/schema'

export type SessionOut = components['schemas']['SessionOut']

export const SOURCE_LABEL: Record<SessionOut['source_kind'], string> = {
  github_repo: 'Repo',
  web_url: 'Link',
  upload_pdf: 'Upload',
}

const SOURCE_ICON: Record<SessionOut['source_kind'], string> = {
  github_repo: 'M2 4h12v9H2z M2 7h12',
  web_url: 'M6 10l4-4 M5 8l-2 2a2 2 0 0 0 3 3l2-2 M8 5l2-2a2 2 0 0 1 3 3l-2 2',
  upload_pdf: 'M4 2h5l3 3v9H4z M9 2v4h3 M6 9h4 M6 11h4',
}

const STATUS_REASONS: Record<string, string> = {
  snapshot_fetch_failed: 'Could not fetch the repository from GitHub.',
  github_rate_limited: 'GitHub rate limit reached. Try again later.',
  github_unavailable: 'GitHub is unavailable. Try again later.',
  internal_error: 'Something went wrong on our side.',
  snapshot_too_large: 'The repository is too large.',
  interrupted: 'Preparation was interrupted by a restart. Start again with New session.',
  // Document preparation (DESIGN.md "Document preparation failures"); never the URL itself.
  bad_url: 'Enter an HTTP or HTTPS URL.',
  url_not_public: 'The link must point to a public web address.',
  fetch_failed: "The page couldn't be fetched. Check the link and try again.",
  too_large: 'The source is over the size limit.',
  unsupported_type: 'This kind of source is not supported. Use a web page or a PDF.',
  encrypted_pdf: "The PDF is encrypted, so its text can't be read.",
  too_little_text: 'The source has too little text to read.',
  extract_failed: "The text couldn't be extracted from the source.",
}

export function preparationReason(reason: string): string {
  return STATUS_REASONS[reason] ?? reason.replaceAll('_', ' ')
}

type DocumentFields = Pick<SessionOut, 'source_kind' | 'doc_title' | 'doc_host' | 'doc_file_name'>

/** A document session's name: the Link title and host, or the Upload file name. */
export function documentTitle(s: DocumentFields): { title: string; host: string | null } {
  if (s.source_kind === 'upload_pdf')
    return { title: s.doc_file_name || SOURCE_LABEL.upload_pdf, host: null }
  return { title: s.doc_title || SOURCE_LABEL[s.source_kind], host: s.doc_host }
}

/** "Couldn't prepare document" with the reason in plain language (Failure Notice layout). */
export function PreparationFailure({ reason }: { reason: string }): ReactElement {
  return (
    <div className="failure-notice" role="alert">
      <p className="failure-head">
        <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M8 3v6m0 3v.5" />
        </svg>
        <strong>Couldn&apos;t prepare document</strong>
      </p>
      <p>{preparationReason(reason)}</p>
    </div>
  )
}

function SessionName({ s }: { s: SessionOut }): ReactElement {
  if (s.source_kind === 'github_repo') return <>{s.repo_full_name ?? SOURCE_LABEL.github_repo}</>
  const { title, host } = documentTitle(s)
  return (
    <>
      {title}
      {host ? <span className="quiet"> · {host}</span> : null}
    </>
  )
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ['year', 31_536_000],
  ['month', 2_592_000],
  ['day', 86_400],
  ['hour', 3_600],
  ['minute', 60],
]

export function relativeTime(iso: string, now: number = Date.now()): string {
  const seconds = Math.round((new Date(iso).getTime() - now) / 1000)
  const fmt = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return fmt.format(Math.round(seconds / size), unit)
  }
  return fmt.format(0, 'second')
}

export function SessionList({
  sessions,
  reconnectGithub = false,
  onOpen,
}: {
  sessions: SessionOut[] | null
  reconnectGithub?: boolean
  onOpen: (id: string) => void
}): ReactElement {
  return (
    <>
      {reconnectGithub && (
        <p className="help">
          <a className="link" href="/settings?connect=github">
            Reconnect GitHub to see your repo sessions.
          </a>
        </p>
      )}
      {sessions?.length === 0 && (
        <p className="quiet">No sessions yet. Start one with New session.</p>
      )}
      {sessions && sessions.length > 0 && (
        <ul className="sessions">
          {sessions.map((s) => (
            <li key={s.id}>
              <button type="button" className="session-row" onClick={() => onOpen(s.id)}>
                <span className="repo">
                  <svg
                    className="ic"
                    viewBox="0 0 16 16"
                    role="img"
                    aria-label={SOURCE_LABEL[s.source_kind]}
                  >
                    <path d={SOURCE_ICON[s.source_kind]} />
                  </svg>{' '}
                  <SessionName s={s} />
                </span>
                <span className="ref num">{s.ref}</span>
                {s.commit_sha ? <code>{s.commit_sha.slice(0, 7)}</code> : null}
                <span className={`status status-${s.status}`}>
                  {s.status}
                  {s.status === 'failed' && s.status_reason
                    ? `: ${preparationReason(s.status_reason)}`
                    : ''}
                </span>
                <time className="num" dateTime={s.created_at}>
                  {relativeTime(s.created_at)}
                </time>
                {s.shared && <span className="tag">Shared</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}
