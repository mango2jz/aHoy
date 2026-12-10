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
    ungrabbed: new Set<string>(),
    autoungrabify: null as boolean | null,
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
      renderedWidth: () => 20,
      grabbable: () => !state.ungrabbed.has(id ?? ''),
      ungrabify: () => {
        if (id) state.ungrabbed.add(id)
      },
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
        const made = ele(el.data.id as string, el.data)
        if (el.group === 'nodes') els.set(el.data.id as string, made)
        return made
      },
      autoungrabify: (v: boolean) => {
        state.autoungrabify = v
      },
      resize: () => undefined,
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
  fake.state.ungrabbed.clear()
  fake.state.autoungrabify = null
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
  it('draws the hold ring on a held waypoint and removes it when the wheel opens', () => {
    vi.useFakeTimers()
    fake.state.boxes.set('a', { x1: 0, y1: 0, x2: 20, y2: 20, w: 20, h: 20 })
    fake.state.positions.set('a', { x: 10, y: 10 })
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
    const ring = container.querySelector('.hold-ring')!
    expect(ring).not.toBeNull()
    // disc radius 10 + 7 px gap at zoom 1
    expect(ring.getAttribute('r')).toBe('17')
    expect((ring as SVGCircleElement).style.strokeDashoffset).toBe('0')
    act(() => void vi.advanceTimersByTime(300))
    expect(onHold).toHaveBeenCalledTimes(1)
    expect(container.querySelector('.hold-ring')).toBeNull()
  })

  it('removes the hold ring when the press moves or ends early', () => {
    vi.useFakeTimers()
    fake.state.boxes.set('a', { x1: 0, y1: 0, x2: 20, y2: 20, w: 20, h: 20 })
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
    fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 30, clientY: 10 })
    expect(container.querySelector('.hold-ring')).toBeNull()
    fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 10, clientY: 10 })
    expect(container.querySelector('.hold-ring')).not.toBeNull()
    fireEvent.pointerUp(canvas, { pointerId: 1, clientX: 10, clientY: 10 })
    expect(container.querySelector('.hold-ring')).toBeNull()
    act(() => void vi.advanceTimersByTime(300))
    expect(onHold).not.toHaveBeenCalled()
  })

  it('only draws knowledge marks, and locks them while the wheel is open', () => {
    const withIntakeAndTool = [
      ...nodes,
      { id: 't', kind: 'tool', parent_id: 'a', created_at: t(3) },
      { id: 'i', kind: 'intake', parent_id: 'r', created_at: t(4) },
    ] as unknown as GraphNode[]
    const props = { activeSteps: [], selectedId: null, onSelect: () => undefined }
    const { getByRole, rerender } = render(<GraphView {...props} nodes={withIntakeAndTool} />)
    expect(window.__ahoyNodePos?.('t')).toBeNull()
    expect(window.__ahoyNodePos?.('i')).not.toBeNull()
    expect(fake.state.ungrabbed.has('i')).toBe(true)
    expect(fake.state.ungrabbed.has('a')).toBe(false)
    expect(getByRole('group', { name: 'Chart key and counts' }).textContent).toBe(
      'aSession chartActive routeRootIntake2 waypoints',
    )
    expect(fake.state.autoungrabify).toBe(false)
    rerender(<GraphView {...props} nodes={withIntakeAndTool} wheelOpen />)
    expect(fake.state.autoungrabify).toBe(true)
  })

  it('draws the failure count in red on its anchor and removes it after dismissal', () => {
    const props = { nodes, activeSteps: [], selectedId: null, onSelect: () => undefined }
    const step = {
      id: 'failed',
      parent_node_id: 'a',
      status: 'error' as const,
      wedge: 'deeper',
      error: 'boom',
      dismissed: false,
    }
    const { container, rerender } = render(<GraphView {...props} steps={[step]} />)
    const caption = container.querySelector('[data-node-id="a"] text[fill="var(--red)"]')
    expect(caption?.getAttribute('fill')).toBe('var(--red)')
    expect(caption?.textContent).toBe('1 failed')
    expect(caption?.querySelector('.num')?.textContent).toBe('1')
    rerender(<GraphView {...props} steps={[{ ...step, dismissed: true }]} />)
    expect(container.querySelector('[data-node-id="a"] text[fill="var(--red)"]')).toBeNull()
  })

  it('renders stable waypoint numbers in mono with the active route color', () => {
    const props = { nodes, activeSteps: [], onSelect: () => undefined }
    const { container, rerender } = render(<GraphView {...props} selectedId="a" />)
    const numberFor = (id: string) =>
      container.querySelector(`[data-node-id="${id}"] .graph-step-number`)
    expect(numberFor('r')).toBeNull()
    expect(numberFor('a')?.textContent).toBe('1')
    expect(numberFor('a')?.classList.contains('num')).toBe(true)
    expect(numberFor('a')?.getAttribute('fill')).toBe('var(--route)')
    expect(numberFor('b')?.textContent).toBe('2')
    expect(numberFor('b')?.getAttribute('fill')).toBe('var(--ink-3)')
    rerender(<GraphView {...props} selectedId="b" />)
    expect(numberFor('a')?.getAttribute('fill')).toBe('var(--ink-3)')
    expect(numberFor('b')?.getAttribute('fill')).toBe('var(--route)')
  })
})
