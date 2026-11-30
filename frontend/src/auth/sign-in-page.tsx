import { useEffect, type ReactElement } from 'react'
import { api } from '../api/client'
import { navigate } from '../app/navigation'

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
    <main className="signin">
      <h1>aHoy</h1>
      <button
        type="button"
        className="primary"
        onClick={() => window.location.assign('/auth/github/login')}
      >
        Sign in with GitHub
      </button>
      <p>
        aHoy reads code from repos you choose and sends it to Google Gemini, so it can explain it to
        you.
      </p>
    </main>
  )
}
