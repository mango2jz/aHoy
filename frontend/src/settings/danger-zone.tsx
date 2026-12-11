import { useCallback, useEffect, useState, type ReactElement } from 'react'
import { api, ApiError, SIGNIN_PATH, type ResponseBody } from '../api/client'
import type { Me } from '../app/avatar-menu'

type Lost = ResponseBody<'/api/me/inaccessible-sessions', 'get'>

function day(iso: string): string {
  return iso.slice(0, 10)
}

/** "Sessions I can no longer open": owned repo sessions whose GitHub access is gone. */
export function LostSessions(): ReactElement {
  const [list, setList] = useState<Lost | null>(null)
  const [failed, setFailed] = useState(false)
  const [deleteFailed, setDeleteFailed] = useState<string | null>(null)

  const load = useCallback((): void => {
    api
      .get('/api/me/inaccessible-sessions')
      .then(setList)
      .catch(() => setFailed(true)) // 401 redirects inside the client; 503 offers Retry
  }, [])
  useEffect(() => {
    load()
  }, [load])

  function remove(id: string): void {
    setDeleteFailed(null)
    api
      .delete('/api/sessions/{id}', { path: { id } })
      .then(() => setList((l) => l?.filter((s) => s.id !== id) ?? l))
      .catch(() => setDeleteFailed(id))
  }

  return (
    <section className="sect" id="lost" aria-labelledby="h-lost">
      <h2 id="h-lost">Sessions I can no longer open</h2>
      {failed ? (
        <p role="alert" className="err-text">
          Couldn&apos;t check your repo access.{' '}
          <button
            type="button"
            className="btn quiet small"
            onClick={() => {
              setFailed(false)
              load()
            }}
          >
            Retry
          </button>
        </p>
      ) : list === null ? (
        <p role="status" className="quiet">
          Loading…
        </p>
      ) : list.length === 0 ? (
        <p className="lead none">
          None. If you lose access to a repo on GitHub, its sessions move here so you can delete
          them.
        </p>
      ) : (
        <>
          <p className="lead">
            You lost access to these repos on GitHub. Deleting a session removes its waypoints from
            aHoy.
          </p>
          <ul className="lost" aria-label="Sessions I can no longer open">
            {list.map((s) => (
              <li key={s.id}>
                <b>{s.repo_full_name}</b>
                <span className="num">{day(s.created_at)}</span>
                <span className="spacer" />
                {deleteFailed === s.id ? (
                  <span role="alert" className="err-text">
                    Couldn&apos;t delete it.
                  </span>
                ) : null}
                <button
                  type="button"
                  className="btn danger small"
                  aria-label={`Delete ${s.repo_full_name} session`}
                  onClick={() => remove(s.id)}
                >
                  Delete
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}

/** "Delete my account": the button stays disabled until the handle is typed. */
export function DeleteAccount({
  me: { login, github },
}: {
  me: Pick<Me, 'login' | 'github'>
}): ReactElement {
  const [typed, setTyped] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const ready = login !== '' && typed.trim().toLowerCase() === login.toLowerCase() && !busy

  function remove(): void {
    setBusy(true)
    setError(null)
    api
      .delete('/api/me', { body: { confirm_login: typed.trim() } })
      .then(() => window.location.assign(SIGNIN_PATH))
      .catch((e: unknown) => {
        setBusy(false)
        setError(
          e instanceof ApiError && e.reason === 'confirm_login_mismatch'
            ? "That doesn't match your account handle. Nothing was deleted."
            : "Couldn't delete the account. Nothing was deleted.",
        )
      })
  }

  return (
    <section className="sect" id="account" aria-labelledby="h-acct">
      <h2 id="h-acct">Delete my account</h2>
      <p className="lead">
        {github === 'none'
          ? 'Removes all your sessions, waypoints and settings from aHoy.'
          : 'Removes all your sessions, waypoints, settings and GitHub tokens from aHoy, and revokes its access on GitHub.'}{' '}
        This cannot be undone.
      </p>
      <div className="addrow">
        <label className="lab" htmlFor="confirm">
          Type <code>{login}</code> to confirm
        </label>
        <input
          className="input m"
          id="confirm"
          autoComplete="off"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
        <button type="button" className="btn danger" disabled={!ready} onClick={remove}>
          Delete account
        </button>
      </div>
      {error ? (
        <p role="alert" className="err-text">
          {error}
        </p>
      ) : null}
    </section>
  )
}
