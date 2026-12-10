import { createElement } from 'react'
import { Wheel, type WheelProps } from '../src/wheel/wheel'
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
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
    'Show source',
    'Learn…',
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
  it.each(['web_url', 'upload_pdf'] as const)(
    'never allows blocked commands for %s',
    (sourceKind) => {
      const r = firstRing({ hasDirections: true, allowBlocked: true, sourceKind })
      expect(r.map((w) => w.label)).toEqual(FIXED.slice(0, 6))
    },
  )
  it('has no model text', () => {
    exploreRing([{ label: 'Model idea', instruction: 'x', target: 'goal' }])
    const r = firstRing({ hasDirections: true, allowBlocked: true })
    expect(r.map((w) => w.label)).toEqual(FIXED)
  })
})

describe('exploreRing', () => {
  it('prioritizes targets before trimming and preserves the order within a target', () => {
    const r = exploreRing([
      { label: 'Tangent', instruction: 't', target: 'tangent' },
      { label: 'Goal A', instruction: 'g1', target: 'goal' },
      { label: 'Assumption', instruction: 'a', target: 'assumption' },
      { label: 'Goal B', instruction: 'g2', target: 'goal' },
      { label: 'Tangent 2', instruction: 't2', target: 'tangent' },
      { label: 'Prerequisite', instruction: 'u', target: 'unknown_prerequisite' },
    ])
    expect(r.map((d) => d.label)).toEqual([
      'Prerequisite',
      'Goal A',
      'Goal B',
      'Assumption',
      'Tangent',
    ])
  })
  it('trims to 5 keeping order and skips empties', () => {
    const moves = Array.from({ length: 7 }, (_, i) => ({
      label: `L${i}`,
      instruction: `I${i}`,
      target: 'tangent' as const,
    }))
    expect(exploreRing(moves).map((d) => d.label)).toEqual(['L0', 'L1', 'L2', 'L3', 'L4'])
    const r = exploreRing([
      { label: '', instruction: 'a', target: 'goal' },
      { label: 'b', instruction: ' ', target: 'goal' },
      { label: 'c', instruction: 'd', target: 'goal' },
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
    expect(steerBody({ kind: 'fixed', id: 'show_source' }).instruction).toBe(
      'Walk through the actual code or text for this, line by line or passage by passage.',
    )
    expect(steerBody({ kind: 'fixed', id: 'simpler' }).instruction).toBe(
      'Explain this more simply for a beginner, with an analogy.',
    )
    expect(steerBody({ kind: 'custom', text: '  hi  ' })).toEqual({
      wedge: 'custom',
      instruction: 'hi',
    })
    expect(
      steerBody({ kind: 'direction', d: { index: 0, label: 'l', instruction: ' go  ' } }),
    ).toEqual({
      wedge: 'explore',
      instruction: ' go  ',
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

describe('wheel rings', () => {
  afterEach(cleanup)

  const key = (value: string) => fireEvent.keyDown(document.activeElement!, { key: value })
  const setup = (overrides: Partial<WheelProps> = {}) => {
    const onChoose = vi.fn()
    const onCancel = vi.fn()
    const props: WheelProps = {
      center: { x: 500, y: 400 },
      openedBy: 'keyboard',
      blockedCommands: [],
      nextMoves: [{ label: 'Read its source', instruction: ' Read it now. ', target: 'goal' }],
      nodeLabel: 'Overview',
      onChoose,
      onCancel,
      ...overrides,
    }
    const view = render(createElement(Wheel, props))
    return { onChoose, onCancel, ...view }
  }

  const openLearn = () => {
    for (let i = 0; i < 3; i++) key('ArrowRight')
    key('Enter')
  }

  it('opens Learn with arrows, focuses actions clockwise from the top and sends Quiz me', () => {
    const { onChoose } = setup()
    openLearn()
    expect(
      screen
        .getAllByRole('menuitem')
        .slice(6)
        .map((item) => item.getAttribute('aria-label')),
    ).toEqual(['Simpler', 'Explain it back', 'Quiz me', 'Challenge'])
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Simpler' }))
    key('ArrowRight')
    key('ArrowRight')
    key('Enter')
    expect(onChoose).toHaveBeenCalledWith({
      wedge: 'quiz',
      instruction: 'Quiz me on this waypoint.',
    })
  })

  it('opens the panel explanation through the Learn action', () => {
    const onExplainBack = vi.fn()
    const { onChoose } = setup({ onExplainBack })
    openLearn()
    key('ArrowRight')
    key('Enter')
    expect(onExplainBack).toHaveBeenCalledOnce()
    expect(onChoose).not.toHaveBeenCalled()
  })

  it('focuses the Explore direction, displays the full instruction and chooses it verbatim', () => {
    const { onChoose } = setup()
    key('ArrowRight')
    key('Enter')
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Read its source' }))
    expect(screen.getByRole('status').textContent).toBe(' Read it now. ')
    key('Enter')
    expect(onChoose).toHaveBeenCalledWith({ wedge: 'explore', instruction: ' Read it now. ' })
  })

  it('opens Learn while held and releases on the north action', () => {
    vi.useFakeTimers()
    try {
      const { onChoose } = setup({ openedBy: 'pointer' })
      fireEvent(window, new MouseEvent('pointermove', { clientX: 580, clientY: 480 }))
      act(() => {
        vi.advanceTimersByTime(250)
      })
      expect(screen.getByRole('menuitem', { name: 'Simpler' })).toBeTruthy()
      fireEvent(window, new MouseEvent('pointerup', { clientX: 500, clientY: 180 }))
      expect(onChoose).toHaveBeenCalledWith(expect.objectContaining({ wedge: 'simpler' }))
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels an open second ring with Escape', () => {
    const { onCancel, onChoose } = setup()
    openLearn()
    key('Escape')
    expect(onCancel).toHaveBeenCalledOnce()
    expect(onChoose).not.toHaveBeenCalled()
  })
})
