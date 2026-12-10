import { useCallback, useEffect, useState, type ReactElement } from 'react'
import { ApiError, api } from '../api/client'
import { AvatarMenu, type Me } from '../app/avatar-menu'
import { navigate } from '../app/navigation'
import { TopBar } from '../app/top-bar'
import { SourceTabs } from './source-tabs'
import { SessionList, type SessionOut } from './session-list'

export function HomePage(): ReactElement {
  const [me, setMe] = useState<Me | null>(null)
  const [sessions, setSessions] = useState<SessionOut[] | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [picking, setPicking] = useState(false)

  const load = useCallback(() => {
    api
      .get('/api/sessions')
      .then(setSessions)
      .catch((err: unknown) => {
        if (err instanceof ApiError && err.status === 401) return
        if (err instanceof ApiError && err.status === 503) setUnavailable(true)
        else setLoadFailed(true)
      })
  }, [])

  const retry = (): void => {
    setUnavailable(false)
    setLoadFailed(false)
    load()
  }

  useEffect(() => {
    api
      .get('/api/me')
      .then(setMe)
      .catch(() => undefined) // 401 redirects inside the client
    load()
  }, [load])

  return (
    <div className="screen-page">
      <TopBar>
        <span className="owner">{me && <AvatarMenu me={me} />}</span>
      </TopBar>
      <div className={picking ? 'home-split open' : 'home-split'}>
        <main className="home">
          <div className="toolbar">
            <h1>Sessions</h1>
            <button type="button" className="btn" onClick={() => setPicking(true)}>
              New session
            </button>
          </div>
          {unavailable && (
            <div role="alert" className="banner">
              GitHub is unavailable right now, so your sessions cannot be listed.{' '}
              <button type="button" className="btn quiet small" onClick={retry}>
                Retry
              </button>
            </div>
          )}
          {loadFailed && (
            <div role="alert" className="banner">
              Could not load your sessions.{' '}
              <button type="button" className="btn quiet small" onClick={retry}>
                Retry
              </button>
            </div>
          )}
          {sessions && <SessionList sessions={sessions} onOpen={(id) => navigate(`/s/${id}`)} />}
        </main>
        {picking && (
          <SourceTabs
            onClose={() => setPicking(false)}
            onCreated={(id) => {
              setPicking(false)
              navigate(`/s/${id}`)
            }}
          />
        )}
      </div>
    </div>
  )
}
