import { useEffect, useState, type ReactElement } from 'react'
import { ApiError, api } from '../api/client'
import type { components } from '../api/schema'
import { Dialog } from '../app/dialog'

type RepoOut = components['schemas']['RepoOut']

const REASON_MESSAGES: Record<string, string> = {
  bad_ref: 'That is not a valid branch, tag or commit SHA.',
  ref_not_found: 'That branch, tag or commit was not found in this repository.',
  ref_not_on_default_branch: 'That commit is not reachable from the default branch.',
  tree_truncated: 'This repository is too large for GitHub to list its files.',
  too_many_files: 'This repository has too many files.',
  repo_too_large: 'This repository is too large.',
}

export function createErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 422 && typeof err.reason === 'string' && err.reason in REASON_MESSAGES) {
      return REASON_MESSAGES[err.reason]!
    }
    if (err.status === 404 && err.reason === 'repo_not_found') {
      return 'That repository was not found, or aHoy no longer has access to it.'
    }
    if (err.status === 422) return 'That session could not be created.'
  }
  return 'Could not create the session. Try again.'
}

function isNoticeRequired(err: unknown): boolean {
  return (
    err instanceof ApiError && err.status === 409 && err.reason === 'private_repo_notice_required'
  )
}

export function RepoPicker({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (sessionId: string) => void
}): ReactElement {
  const [repos, setRepos] = useState<RepoOut[] | null>(null)
  const [installUrl, setInstallUrl] = useState('')
  const [loadError, setLoadError] = useState(false)
  const [filter, setFilter] = useState('')
  const [picked, setPicked] = useState<RepoOut | null>(null)
  const [ref, setRef] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    api
      .get('/api/repos')
      .then((r) => {
        if (!live) return
        setRepos(r.repos)
        setInstallUrl(r.install_url)
      })
      .catch(() => {
        if (live) setLoadError(true)
      })
    return () => {
      live = false
    }
  }, [])

  async function create(repo: RepoOut, refText: string): Promise<string | null> {
    const trimmed = refText.trim()
    const body = {
      repo_id: repo.id,
      ...(trimmed !== '' && trimmed !== repo.default_branch ? { ref: trimmed } : {}),
    }
    const created = await api.post('/api/sessions', { body })
    return created.id
  }

  async function submit(): Promise<void> {
    if (!picked || busy) return
    setBusy(true)
    setError(null)
    try {
      onCreated((await create(picked, ref))!)
    } catch (err) {
      if (isNoticeRequired(err)) setNotice(true)
      else setError(createErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function acknowledge(): Promise<void> {
    if (!picked || busy) return
    setBusy(true)
    setError(null)
    try {
      await api.post('/api/me/private-repo-notice')
      onCreated((await create(picked, ref))!)
    } catch (err) {
      setNotice(false)
      setError(createErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  if (notice && picked) {
    return (
      <Dialog key="notice" title="Private repository" onClose={() => setNotice(false)}>
        <p>
          <strong>{picked.full_name}</strong> is private. To explain it, aHoy sends its code to
          Google Gemini. Only continue if you are allowed to share this code with Google.
        </p>
        <div className="actions">
          <button
            type="button"
            className="primary"
            disabled={busy}
            onClick={() => void acknowledge()}
          >
            I understand
          </button>
          <button type="button" onClick={() => setNotice(false)}>
            Cancel
          </button>
        </div>
      </Dialog>
    )
  }

  const shown = (repos ?? []).filter((r) =>
    r.full_name.toLowerCase().includes(filter.trim().toLowerCase()),
  )

  return (
    <Dialog key="picker" title="New session" onClose={onClose}>
      {loadError && <p role="alert">Could not load your repositories. Try again.</p>}
      {repos === null && !loadError && <p>Loading repositories...</p>}
      {repos !== null && repos.length === 0 && (
        <p>
          No repositories yet.{' '}
          <a href={installUrl} rel="noopener noreferrer">
            Install on GitHub
          </a>{' '}
          and choose the repos aHoy may read.
        </p>
      )}
      {repos !== null && repos.length > 0 && !picked && (
        <>
          <label>
            Search repositories
            <input type="search" value={filter} onChange={(e) => setFilter(e.target.value)} />
          </label>
          <ul className="repos">
            {shown.map((r) => (
              <li key={r.id}>
                <button
                  type="button"
                  onClick={() => {
                    setPicked(r)
                    setRef(r.default_branch)
                    setError(null)
                  }}
                >
                  {r.full_name}
                  {r.private && <span className="badge">Private</span>}
                </button>
              </li>
            ))}
          </ul>
          {shown.length === 0 && <p>No repositories match.</p>}
        </>
      )}
      {picked && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void submit()
          }}
        >
          <p>
            <strong>{picked.full_name}</strong>
          </p>
          <label>
            Branch, tag or SHA
            <input type="text" value={ref} onChange={(e) => setRef(e.target.value)} />
          </label>
          <div className="actions">
            <button type="submit" className="primary" disabled={busy}>
              Create session
            </button>
            <button type="button" onClick={() => setPicked(null)}>
              Back
            </button>
          </div>
        </form>
      )}
      {error && <p role="alert">{error}</p>}
      {repos !== null && repos.length > 0 && installUrl && (
        <p>
          <a href={installUrl} rel="noopener noreferrer">
            Install on GitHub
          </a>{' '}
          to add more repositories.
        </p>
      )}
      <div className="actions">
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
    </Dialog>
  )
}
