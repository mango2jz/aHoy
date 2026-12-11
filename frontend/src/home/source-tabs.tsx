import { useEffect, useRef, useState, type ReactElement } from 'react'
import { api, ApiError, limitMessage, type ResponseBody } from '../api/client'
import { Dialog } from '../app/dialog'
import { RepoPicker } from './repo-picker'
import { PreparationFailure, preparationReason } from './session-list'
import './source-tabs.css'

const SOURCES = ['Repo', 'Link', 'Upload'] as const
type Source = (typeof SOURCES)[number]
type DocumentInput = string | File

async function createDocument(
  input: DocumentInput,
): Promise<ResponseBody<'/api/sessions/upload', 'post'>> {
  if (typeof input === 'string') {
    return api.post('/api/sessions', { body: { source: { kind: 'web_url', url: input } } })
  }

  const body = new FormData()
  body.set('file', input)
  const response = await fetch('/api/sessions/upload', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { Accept: 'application/json', 'X-Ahoy-CSRF': '1' },
    body,
  })
  if (response.status === 401) window.location.assign('/signin')
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    throw new ApiError(response.status, error?.detail ?? response.statusText)
  }
  return response.json()
}

export async function submitDocument(input: DocumentInput, acknowledge = false): Promise<string> {
  if (acknowledge) await api.post('/api/me/document-notice')
  return (await createDocument(input)).id
}

export function SourceTabs({
  repoEnabled,
  onClose,
  onCreated,
}: {
  repoEnabled: boolean
  onClose: () => void
  onCreated: (id: string) => void
}): ReactElement {
  const tabList = useRef<HTMLDivElement>(null)
  const [source, setSource] = useState<Source>(repoEnabled ? 'Repo' : 'Link')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [notice, setNotice] = useState<DocumentInput | null>(null)
  const [status, setStatus] = useState('')
  // A document refusal carries its reason and shows the "Couldn't prepare document" notice.
  const [error, setErrorState] = useState<{ text: string; reason: string | null }>({
    text: '',
    reason: null,
  })
  const setError = (text: string, reason: string | null = null): void =>
    setErrorState({ text, reason })
  const busy = status !== ''

  useEffect(() => {
    // The dialog's first button is disabled when the active tab starts on Link.
    if (!repoEnabled) tabList.current?.querySelector<HTMLElement>('#source-tab-Link')?.focus()
  }, [repoEnabled])

  function chooseFile(files: FileList | null): void {
    const picked = files?.item(0) ?? null
    setNotice(null)
    setFile(picked && files?.length === 1 ? picked : null)
    setError(picked && files?.length !== 1 ? 'Choose one PDF.' : '')
  }

  async function submit(input: DocumentInput | null, acknowledge = false): Promise<void> {
    if (!input || busy) return
    const parsed = typeof input === 'string' ? URL.parse(input) : null
    if (typeof input === 'string' && (!parsed || !['http:', 'https:'].includes(parsed.protocol))) {
      setError('Enter an HTTP or HTTPS URL.')
      return
    }
    setStatus(parsed ? `Fetching ${parsed.host}…` : 'Uploading PDF…')
    setError('')
    try {
      onCreated(await submitDocument(input, acknowledge))
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        err.reason === 'document_notice_required'
      ) {
        setNotice(input)
      } else {
        const limit = limitMessage(err)
        if (limit) setError(limit)
        else if (err instanceof ApiError && err.reason)
          setError(preparationReason(err.reason), err.reason)
        else setError('Could not create the session. Try again.')
      }
    } finally {
      setStatus('')
    }
  }

  function choose(tab: Source): void {
    setSource(tab)
    setNotice(null)
    setError('')
    tabList.current?.querySelector<HTMLElement>(`#source-tab-${tab}`)?.focus()
  }

  return (
    <Dialog
      title="New session"
      onClose={() => {
        if (!document.activeElement?.closest('[aria-modal="true"]')) onClose()
      }}
    >
      <div
        className="source-tabs"
        ref={tabList}
        role="tablist"
        aria-label="Source type"
        onKeyDown={(event) => {
          const enabled: readonly Source[] = repoEnabled ? SOURCES : ['Link', 'Upload']
          const index = enabled.indexOf(source)
          const next =
            event.key === 'ArrowRight'
              ? (index + 1) % enabled.length
              : event.key === 'ArrowLeft'
                ? (index + enabled.length - 1) % enabled.length
                : event.key === 'Home'
                  ? 0
                  : event.key === 'End'
                    ? enabled.length - 1
                    : -1
          const tab = enabled[next]
          if (!tab || busy) return
          event.preventDefault()
          choose(tab)
        }}
      >
        {SOURCES.map((tab) => (
          <button
            key={tab}
            id={`source-tab-${tab}`}
            type="button"
            role="tab"
            aria-selected={source === tab}
            aria-controls={`source-panel-${tab}`}
            tabIndex={source === tab ? 0 : -1}
            disabled={busy || (!repoEnabled && tab === 'Repo')}
            aria-describedby={!repoEnabled && tab === 'Repo' ? 'repo-unavailable' : undefined}
            onClick={() => choose(tab)}
          >
            {tab}
          </button>
        ))}
      </div>
      {!repoEnabled && (
        <p className="help">
          <a className="link" id="repo-unavailable" href="/settings?connect=github">
            Connect GitHub to open repos
          </a>
        </p>
      )}
      {SOURCES.map((tab) =>
        tab !== source ? <div key={tab} id={`source-panel-${tab}`} hidden /> : null,
      )}
      <div role="tabpanel" id={`source-panel-${source}`} aria-labelledby={`source-tab-${source}`}>
        {source === 'Repo' ? (
          <RepoPicker onClose={onClose} onCreated={onCreated} />
        ) : (
          <form
            className="newform"
            onSubmit={(event) => {
              event.preventDefault()
              void submit(source === 'Link' ? url.trim() : file)
            }}
          >
            {source === 'Link' ? (
              <div className="field">
                <label htmlFor="source-url">Page or PDF URL</label>
                <input
                  className="input"
                  id="source-url"
                  type="url"
                  value={url}
                  disabled={busy}
                  required
                  onChange={(event) => {
                    setUrl(event.target.value)
                    setNotice(null)
                    setError('')
                  }}
                />
              </div>
            ) : (
              <div
                className="field pdf-drop"
                onDragOver={(event) => event.preventDefault()}
                onDrop={(event) => {
                  event.preventDefault()
                  if (!busy) chooseFile(event.dataTransfer.files)
                }}
              >
                <label htmlFor="source-pdf">Drop a PDF or choose a file</label>
                <input
                  id="source-pdf"
                  type="file"
                  accept="application/pdf,.pdf"
                  disabled={busy}
                  onChange={(event) => chooseFile(event.target.files)}
                />
                {file ? <p className="quiet">Selected: {file.name}</p> : null}
              </div>
            )}
            {notice !== null ? (
              <section className="document-notice" aria-labelledby="document-notice-title">
                <h3 id="document-notice-title">Document notice</h3>
                <p>aHoy sends the document’s text to Google Gemini to explain it.</p>
                <button
                  className="btn quiet"
                  type="button"
                  disabled={busy}
                  onClick={() => void submit(notice, true)}
                >
                  I understand
                </button>
              </section>
            ) : null}
            {status ? (
              <p role="status" className="quiet">
                {status}
              </p>
            ) : null}
            {error.reason ? (
              <PreparationFailure reason={error.reason} />
            ) : error.text ? (
              <p role="alert" className="err-text">
                {error.text}
              </p>
            ) : null}
            <div className="actions">
              <button
                className="btn"
                disabled={busy || notice !== null || (source === 'Link' ? !url.trim() : !file)}
              >
                {source === 'Link' ? 'Open link' : 'Upload PDF'}
              </button>
              <button type="button" className="btn quiet" disabled={busy} onClick={onClose}>
                Cancel
              </button>
            </div>
          </form>
        )}
      </div>
    </Dialog>
  )
}
