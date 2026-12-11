import { useEffect, useState } from 'react'

export function navigate(path: string): void {
  window.history.pushState(null, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function usePathname(initial?: string): string {
  const [pathname, setPathname] = useState(initial ?? window.location.pathname)
  useEffect(() => {
    const onPop = (): void => setPathname(window.location.pathname)
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])
  return pathname
}
