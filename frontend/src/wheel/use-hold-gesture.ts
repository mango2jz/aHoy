import { useCallback, useEffect, useReducer, useRef } from 'react'
import type { PointerEvent } from 'react'

export interface Point {
  x: number
  y: number
}

export type HoldState =
  { phase: 'idle' } | { phase: 'pending'; origin: Point } | { phase: 'open'; origin: Point }

export type HoldEvent =
  | { type: 'down'; point: Point }
  | { type: 'move'; point: Point; tolerance: number }
  | { type: 'timer' }
  | { type: 'up' }
  | { type: 'cancel' }

export const IDLE: HoldState = { phase: 'idle' }

/** How long a press must stay still to open the wheel (DESIGN.md, Hold ring). */
export const HOLD_MS = 300

/** Pure state machine. `open` is reached only from `pending` on the timer. */
export function holdReducer(state: HoldState, e: HoldEvent): HoldState {
  switch (e.type) {
    case 'down':
      return { phase: 'pending', origin: e.point }
    case 'move':
      if (state.phase !== 'pending') return state
      return Math.hypot(e.point.x - state.origin.x, e.point.y - state.origin.y) >= e.tolerance
        ? IDLE
        : state
    case 'timer':
      return state.phase === 'pending' ? { phase: 'open', origin: state.origin } : state
    case 'up':
    case 'cancel':
      return IDLE
  }
}

export interface HoldOptions {
  holdMs?: number
  moveTolerance?: number
  /** A hold began (idle -> pending): draw the hold ring. */
  onStart?: (point: Point) => void
  onOpen: (point: Point) => void
  onCancel?: () => void
}

export function useHoldGesture({
  holdMs = HOLD_MS,
  moveTolerance = 6,
  onStart,
  onOpen,
  onCancel,
}: HoldOptions) {
  const [, dispatch] = useReducer(holdReducer, IDLE)
  const state = useRef<HoldState>(IDLE)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const cbs = useRef({ onStart, onOpen, onCancel })
  // The pointer that started the current hold; every other pointer is ignored until it ends.
  const pointer = useRef<number | null>(null)

  const clear = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
  }, [])

  const sendRef = useRef<(e: HoldEvent) => void>(() => {})

  const send = useCallback(
    (e: HoldEvent) => {
      const prev = state.current
      const next = holdReducer(prev, e)
      state.current = next
      dispatch(e)
      if (next.phase === 'pending' && e.type === 'down') {
        clear()
        timer.current = setTimeout(() => {
          timer.current = null
          sendRef.current({ type: 'timer' })
        }, holdMs)
        if (prev.phase === 'idle') cbs.current.onStart?.(next.origin)
      }
      if (prev.phase === 'pending' && next.phase === 'idle') {
        clear()
        // movement or pointercancel before the timer; a plain release is a click
        if (e.type !== 'up') cbs.current.onCancel?.()
      }
      if (prev.phase === 'pending' && next.phase === 'open') cbs.current.onOpen(next.origin)
    },
    [clear, holdMs],
  )

  useEffect(() => {
    sendRef.current = send
    cbs.current = { onStart, onOpen, onCancel }
  })

  useEffect(() => clear, [clear])

  const ours = (ev: PointerEvent): boolean => pointer.current === ev.pointerId
  const end = (ev: PointerEvent, e: HoldEvent): void => {
    if (!ours(ev)) return
    pointer.current = null
    send(e)
  }

  return {
    /** True when this pointer starts a hold; false when another pointer already holds. */
    onPointerDown: (ev: PointerEvent): boolean => {
      if (pointer.current !== null && state.current.phase !== 'idle') return false
      pointer.current = ev.pointerId
      try {
        ;(ev.currentTarget as Element | null)?.setPointerCapture?.(ev.pointerId)
      } catch {
        // the pointer may already be gone (or capture is unsupported)
      }
      send({ type: 'down', point: { x: ev.clientX, y: ev.clientY } })
      return true
    },
    onPointerMove: (ev: PointerEvent) => {
      if (!ours(ev)) return
      send({ type: 'move', point: { x: ev.clientX, y: ev.clientY }, tolerance: moveTolerance })
    },
    onPointerUp: (ev: PointerEvent) => end(ev, { type: 'up' }),
    onPointerCancel: (ev: PointerEvent) => end(ev, { type: 'cancel' }),
  }
}
