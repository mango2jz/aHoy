import { useEffect, useRef, useState, type ReactElement } from 'react'
import { api, ApiError, type ResponseBody } from '../api/client'
import type { Me } from '../app/avatar-menu'
import { navigate } from '../app/navigation'
import { TopBar } from '../app/top-bar'

type Pending = ResponseBody<'/auth/link/pending', 'get'>

export function LinkFailure({ reason }: { reason: string }): ReactElement {
  const message =
    reason === 'account_in_use'
      ? 'That identity is already linked to another aHoy account.'
      : reason === 'link_conflict'
        ? 'A different identity from this provider is already linked to your aHoy account.'
        : 'Could not link the account. Try again from Connected accounts.'
  return (
    <div className="failure-notice" role="alert">
      <p className="failure-head">
        <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M8 3v6m0 3v.5" />
        </svg>
        <strong>Account link failed</strong>
      </p>
      <p>{message}</p>
    </div>
  )
}

export function ConnectedAccounts({
  me,
  focusGithub,
}: {
  me: Me
  focusGithub: boolean
}): ReactElement {
  const githubButton = useRef<HTMLButtonElement>(null)
  const [googleEnabled, setGoogleEnabled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    if (focusGithub) githubButton.current?.focus()
  }, [focusGithub, me.github])

  useEffect(() => {
    if (me.google) return
    let live = true
    api
      .get('/auth/providers')
      .then((providers) => {
        if (live) setGoogleEnabled(providers.google === true)
      })
      .catch(() => undefined)
    return () => {
      live = false
    }
  }, [me.google])

  async function connect(provider: 'github' | 'google'): Promise<void> {
    setBusy(true)
    setFailed(false)
    try {
      const { authorize_url } = await api.post(`/auth/${provider}/link`)
      window.location.assign(authorize_url)
    } catch {
      setBusy(false)
      setFailed(true)
    }
  }

  return (
    <section className="sect identity-sheet" id="connected" aria-labelledby="h-connected">
      <h2 id="h-connected">Connected accounts</h2>
      <div className="addrow">
        <b>GitHub</b>
        {me.github !== 'none' && <span>@{me.login}</span>}
        <span className="spacer" />
        {me.github === 'linked' ? (
          <span>Linked</span>
        ) : (
          <button
            ref={githubButton}
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={() => void connect('github')}
          >
            {me.github === 'reconnect' ? 'Reconnect GitHub' : 'Connect GitHub'}
          </button>
        )}
      </div>
      {me.github === 'reconnect' && (
        <p className="lead">Reconnect GitHub to see your repo sessions.</p>
      )}
      {(me.google || googleEnabled) && (
        <div className="addrow">
          <b>Google</b>
          <span className="spacer" />
          {me.google ? (
            <span>Linked{me.google_email ? ` (${me.google_email})` : ''}</span>
          ) : (
            <button
              type="button"
              className="btn quiet"
              disabled={busy}
              onClick={() => void connect('google')}
            >
              Connect Google
            </button>
          )}
        </div>
      )}
      {failed && <LinkFailure reason="link_failed" />}
    </section>
  )
}

export function LinkPage(): ReactElement {
  const [pending, setPending] = useState<Pending | null>(null)
  const [expired, setExpired] = useState(false)
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    api
      .get('/auth/link/pending')
      .then((link) => {
        if (live) setPending(link)
      })
      .catch((err: unknown) => {
        if (!live) return
        if (err instanceof ApiError && (err.status === 400 || err.status === 404)) setExpired(true)
        else setFailed(true)
      })
    return () => {
      live = false
    }
  }, [])

  async function finish(action: 'confirm' | 'cancel'): Promise<void> {
    setBusy(true)
    setFailed(false)
    try {
      if (action === 'cancel') {
        await api.post('/auth/link/cancel')
        navigate('/settings')
        return
      }
      // Confirm follows a 303 to the settings HTML. Preserve its query instead of parsing JSON.
      const response = await fetch('/auth/link/confirm', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-Ahoy-CSRF': '1' },
      })
      if (response.status === 401) {
        window.location.assign('/signin')
        return
      }
      if (response.status === 400 || response.status === 404) {
        setExpired(true)
        return
      }
      if (!response.ok || !response.redirected) throw new Error('Confirm did not redirect')
      navigate(`/settings${new URL(response.url).search}`)
    } catch (err) {
      if (err instanceof ApiError && (err.status === 400 || err.status === 404)) setExpired(true)
      else setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  const identity =
    pending?.provider === 'github' ? `GitHub @${pending.display}` : `Google ${pending?.display}`
  const status = expired ? 'This link request has expired.' : !pending && !failed ? 'Loading…' : ''
  return (
    <div className="screen-page settings-screen">
      <TopBar crumb={<span className="crumb">Settings</span>} />
      <div className="settings identity-layout">
        <div />
        <main className="sheet identity-sheet">
          <h1>{pending && !expired ? `Link ${identity} to this aHoy account?` : 'Link account'}</h1>
          <div className="sect">
            <p role="status" className={status ? undefined : 'sr-only'}>
              {status}
            </p>
            {failed &&
              (pending ? (
                <p role="alert" className="err-text">
                  That didn&apos;t work. Try again.
                </p>
              ) : (
                <LinkFailure reason="link_failed" />
              ))}
            {pending && !expired ? (
              <div className="addrow">
                <button
                  type="button"
                  className="btn"
                  disabled={busy}
                  onClick={() => void finish('confirm')}
                >
                  Confirm
                </button>
                <button
                  type="button"
                  className="btn quiet"
                  disabled={busy}
                  onClick={() => void finish('cancel')}
                >
                  Cancel
                </button>
              </div>
            ) : (
              (expired || failed) && (
                <a className="link" href="/settings">
                  Back to Settings
                </a>
              )
            )}
          </div>
        </main>
      </div>
    </div>
  )
}
