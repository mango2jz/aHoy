import { useEffect, type ReactElement } from 'react'
import { api } from '../api/client'
import { navigate } from '../app/navigation'
import { TopBar } from '../app/top-bar'

export function SignInPage(): ReactElement {
  // Already signed in: go home. A 401 here is the normal case (client skips the redirect on /signin).
  useEffect(() => {
    let live = true
    api
      .get('/api/me')
      .then(() => {
        if (live) navigate('/')
      })
      .catch(() => undefined)
    return () => {
      live = false
    }
  }, [])

  return (
    <div className="screen-page">
      <TopBar />
      <main className="signin">
        <h1>Sign in</h1>
        <p className="intro">
          aHoy reads code from repos you choose and sends it to Google Gemini, so it can explain it
          to you.
        </p>
        <div>
          <button
            type="button"
            className="btn"
            onClick={() => window.location.assign('/auth/github/login')}
          >
            Sign in with GitHub
          </button>
        </div>
        <p className="help">It never writes to GitHub.</p>
      </main>
    </div>
  )
}
