import { useEffect, useState, type ReactElement } from 'react'
import { ApiError, api, limitMessage } from '../api/client'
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
  const limit = limitMessage(err)
  if (limit) return limit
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
  const [needsGithub, setNeedsGithub] = useState(false)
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
        setNeedsGithub(r.github !== 'linked')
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

  function showCreateError(err: unknown): void {
    if (err instanceof ApiError && err.status === 409 && err.reason === 'github_not_linked') {
      setNeedsGithub(true)
    } else setError(createErrorMessage(err))
  }

  async function create(repo: RepoOut, refText: string): Promise<string | null> {
    const trimmed = refText.trim()
    const body: components['schemas']['RepoSource'] = {
      kind: 'github_repo',
      repo_id: repo.id,
      ...(trimmed !== '' && trimmed !== repo.default_branch ? { ref: trimmed } : {}),
    }
    const created = await api.post('/api/sessions', { body: { source: body } })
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
      else showCreateError(err)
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
      showCreateError(err)
    } finally {
      setBusy(false)
    }
  }

  if (needsGithub) {
    return (
      <>
        <p className="help" role="status">
          <a className="link" href="/settings?connect=github">
            Connect GitHub to open repos
          </a>
        </p>
        <div className="actions">
          <button type="button" className="btn quiet" onClick={onClose}>
            Cancel
          </button>
        </div>
      </>
    )
  }

  if (notice && picked) {
    return (
      <Dialog key="notice" title="Private repository" modal onClose={() => setNotice(false)}>
        <p>
          <code>{picked.full_name}</code> is private. To explain it, aHoy sends its code to Google
          Gemini. Only continue if you are allowed to share this code with Google.
        </p>
        <div className="actions">
          <button type="button" className="btn" disabled={busy} onClick={() => void acknowledge()}>
            I understand
          </button>
          <button type="button" className="btn quiet" onClick={() => setNotice(false)}>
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
    <form
      className="newform"
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      <p className="intro">
        aHoy reads one commit of a repo and charts it, starting with Intake. It never writes to
        GitHub.
      </p>
      {loadError && (
        <p role="alert" className="err-text">
          Could not load your repositories. Try again.
        </p>
      )}
      {repos === null && !loadError && <p className="quiet">Loading repositories...</p>}
      {repos !== null && repos.length === 0 && (
        <p className="help">
          No repositories yet.{' '}
          <a className="link" href={installUrl} rel="noopener noreferrer">
            Install on GitHub
          </a>{' '}
          and choose the repos aHoy may read.
        </p>
      )}
      {repos !== null && repos.length > 0 && (
        <div className="field">
          <label htmlFor="repo-search">Search repositories</label>
          <div className="searchbox">
            <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
              <circle cx="7" cy="7" r="4.2" />
              <path d="m10.2 10.2 3.3 3.3" />
            </svg>
            <input
              id="repo-search"
              className="input"
              type="search"
              placeholder="Search the repos aHoy can read"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>
          <ul className="repos">
            {shown.map((r) => (
              <li key={r.id}>
                <button
                  type="button"
                  className="repo-row"
                  aria-pressed={picked?.id === r.id}
                  onClick={() => {
                    setPicked(r)
                    setRef(r.default_branch)
                    setError(null)
                  }}
                >
                  <span className="radio" aria-hidden="true" />
                  <code>{r.full_name}</code>
                  <span className="aside">{r.private ? 'Private' : 'Public'}</span>
                </button>
              </li>
            ))}
          </ul>
          {shown.length === 0 && <p className="quiet">No repositories match.</p>}
        </div>
      )}
      {picked && (
        <div className="field">
          <label htmlFor="repo-ref">Branch, tag or SHA</label>
          <input
            id="repo-ref"
            className="input m"
            type="text"
            autoComplete="off"
            value={ref}
            onChange={(e) => setRef(e.target.value)}
          />
          <p className="help">The session stays pinned to that commit, even if the branch moves.</p>
        </div>
      )}
      {error && (
        <p role="alert" className="err-text">
          {error}
        </p>
      )}
      {repos !== null && repos.length > 0 && installUrl && (
        <p className="help">
          Missing one?{' '}
          <a className="link" href={installUrl} rel="noopener noreferrer">
            Install on GitHub
          </a>{' '}
          to add more repositories.
        </p>
      )}
      <div className="actions">
        <button type="submit" className="btn" disabled={busy || !picked}>
          Open repo
        </button>
        <button type="button" className="btn quiet" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  )
}
