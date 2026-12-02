import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { GraphView } from '../src/graph/graph-view'
import type { ActiveStep, GraphNode } from '../src/graph/to-elements'

// A stand-in for Cytoscape (jsdom has no canvas) that records what the view does to it.
const fake = vi.hoisted(() => {
  type Box = { x1: number; y1: number; x2: number; y2: number; w: number; h: number }
  const state = {
    batches: 0,
    animates: new Map<string, number>(),
    boxes: new Map<string, Box>(),
    positions: new Map<string, { x: number; y: number }>(),
    fitZoom: 2.4,
    zoom: 1,
    centers: 0,
  }
  function ele(id: string | null, data: Record<string, unknown> = {}) {
    return {
      id: () => id,
      empty: () => id === null,
      data: (k?: string | Record<string, unknown>) => {
        if (typeof k === 'string') return data[k]
        if (k) Object.assign(data, k)
        return data
      },
      classes: () => undefined,
      position: () => ({ x: 0, y: 0 }),
      renderedPosition: () => state.positions.get(id ?? '') ?? { x: 0, y: 0 },
      renderedBoundingBox: () =>
        state.boxes.get(id ?? '') ?? { x1: -9, y1: -9, x2: -8, y2: -8, w: 1, h: 1 },
      animate: () => {
        if (id) state.animates.set(id, (state.animates.get(id) ?? 0) + 1)
      },
      stop: () => undefined,
      removeStyle: () => undefined,
    }
  }
  function cytoscape() {
    const els = new Map<string, ReturnType<typeof ele>>()
    let destroyed = false
    const core = {
      on: () => undefined,
      destroy: () => (destroyed = true),
      destroyed: () => destroyed,
      batch: (f: () => void) => {
        state.batches++
        f()
      },
      getElementById: (id: string) => els.get(id) ?? ele(null),
      add: (el: { group: string; data: Record<string, unknown> }) => {
        if (el.group === 'nodes') els.set(el.data.id as string, ele(el.data.id as string, el.data))
      },
      nodes: () => [...els.values()],
      layout: () => ({ run: () => undefined }),
      fit: () => {
        state.zoom = state.fitZoom
      },
      zoom: (v?: number | { level: number }) => {
        if (typeof v === 'number') state.zoom = v
        else if (v) state.zoom = v.level
        return state.zoom
      },
      center: () => {
        state.centers++
      },
      width: () => 800,
      height: () => 600,
    }
    return core
  }
  cytoscape.use = () => undefined
  return { state, cytoscape }
})
vi.mock('cytoscape', () => ({ default: fake.cytoscape }))
vi.mock('cytoscape-fcose', () => ({ default: {} }))

const t = (s: number) => `2026-01-01T00:00:0${s}Z`
const nodes: GraphNode[] = [
  { id: 'r', kind: 'root', parent_id: null, created_at: t(0) },
  { id: 'a', kind: 'waypoint', parent_id: 'r', created_at: t(1), waypoint: { title: 'A' } },
  { id: 'b', kind: 'waypoint', parent_id: 'r', created_at: t(2), waypoint: { title: 'B' } },
] as unknown as GraphNode[]
const running: ActiveStep[] = [{ nodeId: 'a', status: 'running' }]

beforeEach(() => {
  fake.state.batches = 0
  fake.state.animates.clear()
  fake.state.boxes.clear()
  fake.state.positions.clear()
  fake.state.fitZoom = 2.4
  fake.state.zoom = 1
  fake.state.centers = 0
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('GraphView', () => {
  it('caps the fit zoom at 1 (initial layout and the Fit button); zoom in can exceed it', () => {
    const { getByLabelText } = render(
      <GraphView nodes={nodes} activeSteps={[]} selectedId={null} onSelect={() => undefined} />,
    )
    expect(fake.state.zoom).toBe(1)
    expect(fake.state.centers).toBe(1)
    fireEvent.click(getByLabelText('Zoom in'))
    expect(fake.state.zoom).toBe(1.25)
    fireEvent.click(getByLabelText('Fit chart to view'))
    expect(fake.state.zoom).toBe(1)
    fake.state.fitZoom = 0.6
    fireEvent.click(getByLabelText('Fit chart to view'))
    expect(fake.state.zoom).toBe(0.6)
  })

  it('orders the zoom tools out, in, fit', () => {
    const { container } = render(
      <GraphView nodes={nodes} activeSteps={[]} selectedId={null} onSelect={() => undefined} />,
    )
    const names = [...container.querySelectorAll('.graph-tools button')].map((b) =>
      b.getAttribute('aria-label'),
    )
    expect(names).toEqual(['Zoom out', 'Zoom in', 'Fit chart to view'])
  })

  it('same props: no element update; new node array: the pulse is not restarted', () => {
    const props = { selectedId: null, onSelect: () => undefined }
    const { rerender } = render(<GraphView {...props} nodes={nodes} activeSteps={running} />)
    expect(fake.state.batches).toBe(1)
    expect(fake.state.animates.get('a')).toBe(1)
    rerender(<GraphView {...props} nodes={nodes} activeSteps={running} />)
    expect(fake.state.batches).toBe(1)
    // a new array with the same content (and a new activeSteps with the same running set)
    rerender(<GraphView {...props} nodes={[...nodes]} activeSteps={[...running]} />)
    expect(fake.state.animates.get('a')).toBe(1)
    // a different running set restarts it
    rerender(
      <GraphView
        {...props}
        nodes={nodes}
        activeSteps={[...running, { nodeId: 'b', status: 'running' }]}
      />,
    )
    expect(fake.state.animates.get('b')).toBe(1)
  })

  it('a second pointer during a hold does not retarget it', () => {
    vi.useFakeTimers()
    fake.state.boxes.set('a', { x1: 0, y1: 0, x2: 20, y2: 20, w: 20, h: 20 })
    fake.state.boxes.set('b', { x1: 100, y1: 100, x2: 120, y2: 120, w: 20, h: 20 })
    const onHold = vi.fn()
    const { container } = render(
      <GraphView
        nodes={nodes}
        activeSteps={[]}
        selectedId={null}
        onSelect={() => undefined}
        onHold={onHold}
      />,
    )
    const canvas = container.querySelector('.graph-canvas')!
    fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 10, clientY: 10 })
    fireEvent.pointerDown(canvas, { pointerId: 2, button: 0, clientX: 110, clientY: 110 })
    act(() => void vi.advanceTimersByTime(300))
    expect(onHold).toHaveBeenCalledTimes(1)
    expect(onHold.mock.calls[0]![0]).toBe('a')
  })

  it('exposes read-only node positions in client coordinates (non-production), removed on unmount', () => {
    fake.state.positions.set('a', { x: 30, y: 40 })
    const { container, unmount } = render(
      <GraphView nodes={nodes} activeSteps={[]} selectedId={null} onSelect={() => undefined} />,
    )
    const canvas = container.querySelector('.graph-canvas')!
    vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue({
      left: 100,
      top: 50,
    } as DOMRect)
    expect(window.__ahoyNodePos?.('a')).toEqual({ x: 130, y: 90 })
    expect(window.__ahoyNodePos?.('missing')).toBeNull()
    unmount()
    expect(window.__ahoyNodePos).toBeUndefined()
  })
})
