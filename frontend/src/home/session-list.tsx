import type { ReactElement } from 'react'
import type { components } from '../api/schema'

export type SessionOut = components['schemas']['SessionOut']

const STATUS_REASONS: Record<string, string> = {
  snapshot_fetch_failed: 'Could not fetch the repository from GitHub.',
  github_rate_limited: 'GitHub rate limit reached. Try again later.',
  github_unavailable: 'GitHub is unavailable. Try again later.',
  internal_error: 'Something went wrong on our side.',
  snapshot_too_large: 'The repository is too large.',
  interrupted: 'Preparation was interrupted by a restart.',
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
  onOpen,
}: {
  sessions: SessionOut[]
  onOpen: (id: string) => void
}): ReactElement {
  if (sessions.length === 0)
    return <p className="quiet">No sessions yet. Start one with New session.</p>
  return (
    <ul className="sessions">
      {sessions.map((s) => (
        <li key={s.id}>
          <button type="button" className="session-row" onClick={() => onOpen(s.id)}>
            <span className="repo">{s.repo_full_name}</span>
            <span className="ref num">{s.ref}</span>
            <code>{s.commit_sha.slice(0, 7)}</code>
            <span className={`status status-${s.status}`}>
              {s.status}
              {s.status === 'failed' && s.status_reason
                ? `: ${STATUS_REASONS[s.status_reason] ?? s.status_reason}`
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
  )
}
