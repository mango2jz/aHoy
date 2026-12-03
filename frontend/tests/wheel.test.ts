import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { IDLE, holdReducer, useHoldGesture, type HoldState } from '../src/wheel/use-hold-gesture'
import {
  SLOTS,
  angleToIndex,
  angleToSlot,
  exploreRing,
  firstRing,
  steerBody,
  type Slot,
} from '../src/wheel/wedges'

const ALL = SLOTS as Slot[]
const at = (deg: number, r = 100): [number, number] => {
  const a = (deg * Math.PI) / 180
  return [r * Math.sin(a), -r * Math.cos(a)]
}

describe('angleToSlot', () => {
  it.each(SLOTS.map((s, i) => [s, i * 45] as const))('centre of %s', (s, deg) => {
    expect(angleToSlot(...at(deg), ALL)).toBe(s)
  })
  it('boundaries at +-22.5 degrees', () => {
    expect(angleToSlot(...at(22.4), ALL)).toBe('N')
    expect(angleToSlot(...at(22.6), ALL)).toBe('NE')
    expect(angleToSlot(...at(-22.4), ALL)).toBe('N')
    expect(angleToSlot(...at(-22.6), ALL)).toBe('NW')
  })
  it('dead zone gives null', () => {
    expect(angleToSlot(...at(0, 47), ALL)).toBeNull()
    expect(angleToSlot(...at(0, 49), ALL)).toBe('N')
  })
  it('empty slots are not selectable', () => {
    const slots = firstRing({ hasDirections: true, allowBlocked: false }).map((w) => w.slot)
    expect(angleToSlot(...at(315), slots)).toBeNull()
    expect(angleToSlot(...at(270), slots)).toBeNull()
  })
})

describe('angleToIndex', () => {
  it('maps arcs from startDeg', () => {
    expect(angleToIndex(...at(10), 5, 0)).toBe(0)
    expect(angleToIndex(...at(80), 5, 0)).toBe(1)
    expect(angleToIndex(...at(350), 5, 0)).toBe(4)
    expect(angleToIndex(...at(5), 5, 10)).toBe(4)
    expect(angleToIndex(...at(15), 5, 10)).toBe(0)
  })
})

describe('first ring', () => {
  const FIXED = [
    'Deeper',
    'Explore…',
    'Show code',
    'Simpler',
    'Zoom out',
    'Custom…',
    'Allow blocked…',
  ]
  it('disables Explore with no directions, never uses NW', () => {
    const r = firstRing({ hasDirections: false, allowBlocked: true })
    expect(r.find((w) => w.id === 'explore')?.disabled).toBe(true)
    expect(r.some((w) => w.slot === 'NW')).toBe(false)
    expect(r.find((w) => w.id === 'allow_blocked')?.slot).toBe('W')
  })
  it('omits Allow blocked unless asked and enables Explore with directions', () => {
    const r = firstRing({ hasDirections: true, allowBlocked: false })
    expect(r.find((w) => w.id === 'allow_blocked')).toBeUndefined()
    expect(r.find((w) => w.id === 'explore')?.disabled).toBe(false)
  })
  it('has no model text', () => {
    exploreRing([{ label: 'Model idea', instruction: 'x' }])
    const r = firstRing({ hasDirections: true, allowBlocked: true })
    expect(r.every((w) => FIXED.includes(w.label))).toBe(true)
  })
})

describe('exploreRing', () => {
  it('trims to 5 keeping order and skips empties', () => {
    const moves = Array.from({ length: 7 }, (_, i) => ({ label: `L${i}`, instruction: `I${i}` }))
    expect(exploreRing(moves).map((d) => d.label)).toEqual(['L0', 'L1', 'L2', 'L3', 'L4'])
    const r = exploreRing([
      { label: '', instruction: 'a' },
      { label: 'b', instruction: ' ' },
      { label: 'c', instruction: 'd' },
    ])
    expect(r).toEqual([{ index: 0, label: 'c', instruction: 'd' }])
  })
})

describe('steerBody', () => {
  it('builds each kind', () => {
    expect(steerBody({ kind: 'fixed', id: 'deeper' })).toEqual({
      wedge: 'deeper',
      instruction: "Go one level more detailed on this node's topic.",
    })
    expect(steerBody({ kind: 'fixed', id: 'zoom_out' }).instruction).toBe(
      'How does this fit the bigger picture?',
    )
    expect(steerBody({ kind: 'fixed', id: 'show_code' }).instruction).toBe(
      'Walk through the actual code for this, line by line.',
    )
    expect(steerBody({ kind: 'fixed', id: 'simpler' }).instruction).toBe(
      'Explain this more simply, for someone new to the codebase.',
    )
    expect(steerBody({ kind: 'custom', text: '  hi  ' })).toEqual({
      wedge: 'custom',
      instruction: 'hi',
    })
    expect(
      steerBody({ kind: 'direction', d: { index: 0, label: 'l', instruction: 'go' } }),
    ).toEqual({
      wedge: 'explore',
      instruction: 'go',
    })
  })
  it('builds allow_blocked with the exact command and the fixed template', () => {
    const command = '  sqlite3 "a b"; ls  '
    expect(steerBody({ kind: 'allow', command })).toEqual({
      wedge: 'allow_blocked',
      instruction: 'Run the command the captain just allowed.',
      allow_command: command,
    })
  })
  it('throws on empty custom', () => {
    expect(() => steerBody({ kind: 'custom', text: '   ' })).toThrow()
  })
})

describe('holdReducer', () => {
  const p = (x: number, y: number) => ({ x, y })
  it('opens only from pending on timer', () => {
    const s = holdReducer(IDLE, { type: 'down', point: p(0, 0) })
    expect(holdReducer(s, { type: 'timer' }).phase).toBe('open')
    expect(holdReducer(IDLE, { type: 'timer' }).phase).toBe('idle')
  })
  it('moves beyond tolerance cancel', () => {
    const s: HoldState = { phase: 'pending', origin: p(0, 0) }
    expect(holdReducer(s, { type: 'move', point: p(5, 0), tolerance: 6 }).phase).toBe('pending')
    expect(holdReducer(s, { type: 'move', point: p(6, 0), tolerance: 6 }).phase).toBe('idle')
  })
})

describe('useHoldGesture', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())
  const ev = (x: number, y: number, pointerId = 1) =>
    ({ clientX: x, clientY: y, pointerId, currentTarget: null }) as never

  it('opens at 300 ms, not 299', () => {
    const onOpen = vi.fn()
    const { result } = renderHook(() => useHoldGesture({ onOpen }))
    act(() => result.current.onPointerDown(ev(10, 20)))
    act(() => void vi.advanceTimersByTime(299))
    expect(onOpen).not.toHaveBeenCalled()
    act(() => void vi.advanceTimersByTime(1))
    expect(onOpen).toHaveBeenCalledWith({ x: 10, y: 20 })
  })
  it('cancels on 6 px move', () => {
    const onOpen = vi.fn()
    const onCancel = vi.fn()
    const { result } = renderHook(() => useHoldGesture({ onOpen, onCancel }))
    act(() => result.current.onPointerDown(ev(0, 0)))
    act(() => result.current.onPointerMove(ev(3, 0)))
    act(() => result.current.onPointerMove(ev(6, 0)))
    act(() => void vi.advanceTimersByTime(500))
    expect(onOpen).not.toHaveBeenCalled()
    expect(onCancel).toHaveBeenCalledTimes(1)
  })
  it('early release is a click, not an open', () => {
    const onOpen = vi.fn()
    const onCancel = vi.fn()
    const { result } = renderHook(() => useHoldGesture({ onOpen, onCancel }))
    act(() => result.current.onPointerDown(ev(0, 0)))
    act(() => result.current.onPointerUp(ev(0, 0)))
    act(() => void vi.advanceTimersByTime(500))
    expect(onOpen).not.toHaveBeenCalled()
    expect(onCancel).not.toHaveBeenCalled()
  })
  it('ignores other pointers while one is held, and captures the held one', () => {
    const onOpen = vi.fn()
    const onCancel = vi.fn()
    const capture = vi.fn()
    const { result } = renderHook(() => useHoldGesture({ onOpen, onCancel }))
    act(() =>
      result.current.onPointerDown({
        clientX: 0,
        clientY: 0,
        pointerId: 7,
        currentTarget: { setPointerCapture: capture },
      } as never),
    )
    expect(capture).toHaveBeenCalledWith(7)
    act(() => result.current.onPointerDown(ev(50, 50, 8)))
    act(() => result.current.onPointerMove(ev(40, 0, 8)))
    act(() => result.current.onPointerUp(ev(40, 0, 8)))
    act(() => void vi.advanceTimersByTime(300))
    expect(onCancel).not.toHaveBeenCalled()
    expect(onOpen).toHaveBeenCalledWith({ x: 0, y: 0 })
  })
  it('calls onStart once when a hold begins, not for a refused second pointer', () => {
    const onStart = vi.fn()
    const { result } = renderHook(() => useHoldGesture({ onStart, onOpen: vi.fn() }))
    act(() => result.current.onPointerDown(ev(4, 5)))
    expect(onStart).toHaveBeenCalledWith({ x: 4, y: 5 })
    act(() => result.current.onPointerDown(ev(50, 50, 2)))
    expect(onStart).toHaveBeenCalledTimes(1)
  })
  it('clears the timer on unmount', () => {
    const onOpen = vi.fn()
    const { result, unmount } = renderHook(() => useHoldGesture({ onOpen }))
    act(() => result.current.onPointerDown(ev(0, 0)))
    unmount()
    act(() => void vi.advanceTimersByTime(500))
    expect(onOpen).not.toHaveBeenCalled()
  })
})
