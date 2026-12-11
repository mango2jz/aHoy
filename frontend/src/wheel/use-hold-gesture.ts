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

export const HOLD_MS = 300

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
    onPointerDown: (ev: PointerEvent): boolean => {
      if (pointer.current !== null && state.current.phase !== 'idle') return false
      pointer.current = ev.pointerId
      ;(ev.currentTarget as Element | null)?.setPointerCapture?.(ev.pointerId)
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
