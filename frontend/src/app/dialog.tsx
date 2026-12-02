import { useEffect, useRef, type ReactElement, type ReactNode } from 'react'

/**
 * Flat side panel (no scrim). Focus moves in on open, Esc closes, focus returns to the opener on
 * close. Only a `modal` panel traps Tab; the repo picker leaves the page beside it reachable.
 */
export function Dialog({
  title,
  heading,
  modal = false,
  onClose,
  children,
}: {
  title: string
  heading?: string
  modal?: boolean
  onClose: () => void
  children: ReactNode
}): ReactElement {
  const ref = useRef<HTMLDivElement>(null)
  const onCloseRef = useRef(onClose)
  useEffect(() => {
    onCloseRef.current = onClose
  })

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    const node = ref.current
    const first = node?.querySelector<HTMLElement>('input, button, [href], select, textarea')
    ;(first ?? node)?.focus()
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        onCloseRef.current()
        return
      }
      if (e.key !== 'Tab' || !node || !modal) return
      const items = [
        ...node.querySelectorAll<HTMLElement>(
          'input:not([disabled]), button:not([disabled]), a[href], select, textarea',
        ),
      ]
      if (items.length === 0) {
        e.preventDefault()
        return
      }
      const first = items[0]!
      const last = items[items.length - 1]!
      const active = document.activeElement
      if (e.shiftKey && (active === first || active === node)) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && active === last) {
        e.preventDefault()
        first.focus()
      } else if (!node.contains(active)) {
        e.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      opener?.focus?.()
    }
  }, [modal])

  return (
    <aside
      ref={ref}
      role="dialog"
      aria-modal={modal}
      aria-label={title}
      tabIndex={-1}
      className="newpanel"
    >
      <h2>{heading ?? title}</h2>
      {children}
    </aside>
  )
}
