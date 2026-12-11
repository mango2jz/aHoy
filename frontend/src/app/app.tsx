// Tiny path switch: no router library is in the Tech Stack. Navigation uses
// history.pushState + popstate (see navigation.ts).
import type { ReactElement } from 'react'
import { SignInPage } from '../auth/sign-in-page'
import { HomePage } from '../home/home-page'
import { SettingsPage } from '../settings/settings-page'
import { LinkPage } from '../settings/identity'
import { SessionPage } from '../session/session-page'
import { usePathname } from './navigation'
import './app.css'

function NotFound(): ReactElement {
  return (
    <main>
      <h1>Not found</h1>
    </main>
  )
}

export function App({ pathname: initial }: { pathname?: string }): ReactElement {
  const pathname = usePathname(initial)
  if (pathname === '/') return <HomePage />
  if (pathname === '/settings') return <SettingsPage />
  if (pathname === '/settings/link') return <LinkPage />
  if (pathname === '/signin') return <SignInPage />
  const m = /^\/s\/([^/]+)$/.exec(pathname)
  if (m) return <SessionPage key={m[1]} id={decodeURIComponent(m[1]!)} />
  return <NotFound />
}
