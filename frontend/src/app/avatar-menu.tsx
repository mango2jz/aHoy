import { useEffect, useRef, useState, type KeyboardEvent, type ReactElement } from 'react'
import { api } from '../api/client'
import { navigate } from './navigation'
import type { components } from '../api/schema'

export type Me = components['schemas']['Me']

export function AvatarMenu({ me }: { me: Pick<Me, 'login'> }): ReactElement {
  const [open, setOpen] = useState(false)
  const [error, setError] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus()
    const onDown = (e: MouseEvent): void => {
      if (!root.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  function onMenuKey(e: KeyboardEvent<HTMLDivElement>): void {
    if (e.key === 'Escape') {
      e.stopPropagation()
      setOpen(false)
      button.current?.focus()
      return
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
    e.preventDefault()
    const items = [...e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]')]
    if (items.length === 0) return
    const at = items.indexOf(document.activeElement as HTMLElement)
    const step = e.key === 'ArrowDown' ? 1 : -1
    items[(at + step + items.length) % items.length]!.focus()
  }

  async function signOut(): Promise<void> {
    try {
      await api.post('/auth/logout')
      window.location.assign('/signin')
    } catch {
      setError(true)
    }
  }

  return (
    <div className="avatar-menu" ref={root}>
      <button
        type="button"
        ref={button}
        className="avatar-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span className="avatar" aria-hidden="true">
          {me.login.charAt(0).toUpperCase()}
        </span>
        <span className="sr-only">{me.login}</span>
        <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M4.5 6.5 8 10l3.5-3.5" />
        </svg>
      </button>
      {open && (
        <div role="menu" className="menu" ref={menu} onKeyDown={onMenuKey}>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false)
              navigate('/settings')
            }}
          >
            Settings
          </button>
          <button type="button" role="menuitem" onClick={() => void signOut()}>
            Sign out
          </button>
          {error && <p role="alert">Could not sign out. Try again.</p>}
        </div>
      )}
    </div>
  )
}
