import { useEffect, useState, type ReactElement } from 'react'
import type { ThemedToken } from 'shiki/core'
import { api, ApiError, type ResponseBody } from '../api/client'
import { tokenize } from './highlight'

export interface Cite {
  path: string
  start_line: number
  end_line: number
}

type FileOut = ResponseBody<'/api/sessions/{id}/files', 'get'>

const CONTEXT = 5
const MAX_SPAN = 500

const REASONS: Record<string, string> = {
  file_not_found: 'This file is not in the repo at the pinned commit.',
  denylisted: 'This file is hidden because it may hold secrets.',
  session_not_ready: 'The session is still preparing. Try again in a moment.',
  not_a_file: 'This path is not a file.',
  binary_file: 'This is a binary file and cannot be shown.',
  bad_range: 'The cited line range is not valid for this file.',
  snapshot_unavailable: 'The repo snapshot is unavailable right now. Try again later.',
}

export function errorText(e: unknown): string {
  if (e instanceof ApiError) {
    const known = e.reason ? REASONS[e.reason] : undefined
    if (known) return known
    if (e.status === 403) return REASONS['denylisted']!
    if (e.status === 404) return REASONS['file_not_found']!
  }
  return "Couldn't load this file."
}

/** Keep the server-built URL; only point its fragment at the cited lines. */
export function githubUrl(base: string, c: Cite): string {
  return `${base.split('#')[0]}#L${c.start_line}-L${c.end_line}`
}

export function rangeFor(c: Cite): { start: number; end: number } {
  let start = Math.max(1, c.start_line - CONTEXT)
  let end = c.end_line + CONTEXT
  if (end - start + 1 > MAX_SPAN) {
    start = c.start_line
    end = Math.min(c.end_line, start + MAX_SPAN - 1)
  }
  return { start, end }
}

type Result = { key: string; file: FileOut } | { key: string; error: string }

export default function CodeViewer({
  sessionId,
  cite,
  onClose,
}: {
  sessionId: string
  cite: Cite
  onClose: () => void
}): ReactElement {
  const { start, end } = rangeFor(cite)
  const key = `${sessionId}|${cite.path}|${start}|${end}`
  const [result, setResult] = useState<Result | null>(null)
  const [tokens, setTokens] = useState<{ key: string; lines: ThemedToken[][] } | null>(null)

  useEffect(() => {
    let live = true
    api
      .get('/api/sessions/{id}/files', {
        path: { id: sessionId },
        query: { path: cite.path, start, end },
      })
      .then((file) => live && setResult({ key, file }))
      .catch((e: unknown) => live && setResult({ key, error: errorText(e) }))
    return () => {
      live = false
    }
  }, [sessionId, cite.path, start, end, key])

  const current = result?.key === key ? result : null
  const file = current && 'file' in current ? current.file : null

  useEffect(() => {
    if (!file) return
    let live = true
    void tokenize(file.lines.join('\n'), file.path).then((lines) => {
      if (live && lines) setTokens({ key, lines })
    })
    return () => {
      live = false
    }
  }, [file, key])

  const hl = tokens?.key === key ? tokens.lines : null

  return (
    <section className="code-viewer" aria-label={`Code: ${cite.path}`}>
      <div className="codehead">
        <h3>
          <code>
            {cite.path}:{cite.start_line}-{cite.end_line}
          </code>
        </h3>
        {file ? (
          <a
            href={githubUrl(file.github_url, cite)}
            target="_blank"
            rel="noopener noreferrer nofollow"
          >
            <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M6.5 3.5H3v9.5h9.5V9.5M9 2.8h4.2V7M13 3 7.5 8.5" />
            </svg>
            Open on GitHub
          </a>
        ) : null}
        <button type="button" className="btn quiet small" onClick={onClose}>
          Close
        </button>
      </div>
      {!current ? <p role="status">Loading code…</p> : null}
      {current && 'error' in current ? <p role="alert">{current.error}</p> : null}
      {file ? (
        <>
          {file.truncated || file.clipped_lines > 0 ? (
            <p role="note" className="help">
              Some of this file was shortened.
            </p>
          ) : null}
          <pre className="code-lines">
            <code>
              {file.lines.map((text, i) => {
                const n = file.start_line + i
                const cited = n >= cite.start_line && n <= cite.end_line
                return (
                  <div key={n} className={cited ? 'line cited' : 'line'} data-cited={cited}>
                    <span className="ln">{n}</span>
                    <span className="tx">
                      {hl?.[i]
                        ? hl[i].map((t, j) => (
                            <span key={j} style={t.color ? { color: t.color } : undefined}>
                              {t.content}
                            </span>
                          ))
                        : text}
                      {'\n'}
                    </span>
                  </div>
                )
              })}
            </code>
          </pre>
        </>
      ) : null}
    </section>
  )
}
