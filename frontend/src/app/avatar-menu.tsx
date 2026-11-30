import { useState, type ReactElement } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'

export type Me = components['schemas']['Me']

export function AvatarMenu({ me }: { me: Me }): ReactElement {
  const [open, setOpen] = useState(false)
  const [error, setError] = useState(false)

  async function signOut(): Promise<void> {
    try {
      await api.post('/auth/logout')
      window.location.assign('/signin')
    } catch {
      setError(true)
    }
  }

  return (
    <div className="avatar-menu">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span className="avatar" aria-hidden="true">
          {me.login.charAt(0).toUpperCase()}
        </span>
        <span>{me.login}</span>
      </button>
      {open && (
        <div role="menu" className="menu">
          <button type="button" role="menuitem" onClick={() => void signOut()}>
            Sign out
          </button>
          {error && <p role="alert">Could not sign out. Try again.</p>}
        </div>
      )}
    </div>
  )
}
