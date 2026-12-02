import { describe, expect, it } from 'vitest'
import { fixedNodeConstraint } from '../src/graph/pin'
import { buildStyle, toRgb } from '../src/graph/graph-style'
import { figureCounts, stepNumbers, toElements, type GraphNode } from '../src/graph/to-elements'

function node(id: string, kind: GraphNode['kind'], parent: string | null, extra = {}): GraphNode {
  return {
    id,
    kind,
    parent_id: parent,
    session_id: 's',
    step_id: null,
    model: 'm',
    created_at: '2026-01-01T00:00:00Z',
    ...extra,
  }
}

const wp = (title: string) => ({ waypoint: { title } as GraphNode['waypoint'] })
const nodes: GraphNode[] = [
  node('r', 'root', null),
  node('w1', 'waypoint', 'r', wp('Overview')),
  node('t1', 'tool', 'w1'),
  node('b1', 'blocked', 't1'),
  node('w2', 'waypoint', 'b1', wp('Deeper')),
  node('e1', 'error', 'w1', { error: 'boom' }),
]

const byId = (els: ReturnType<typeof toElements>, id: string) => els.find((e) => e.data.id === id)!

describe('toElements', () => {
  it('maps one element per node plus parent->child edges', () => {
    const els = toElements(nodes)
    expect(els.filter((e) => e.group === 'nodes')).toHaveLength(6)
    const edges = els.filter((e) => e.group === 'edges')
    expect(edges).toHaveLength(5)
    expect(byId(els, 'e-w2').data).toMatchObject({ source: 'b1', target: 'w2' })
  })

  it('classes by kind and labels waypoints with step number and title', () => {
    const els = toElements(nodes, { selectedId: 'w2' })
    expect(byId(els, 'r').classes).toBe('root route')
    expect(byId(els, 'w1').classes).toBe('waypoint route')
    expect(byId(els, 't1').classes).toBe('tool route')
    expect(byId(els, 'b1').classes).toBe('blocked route')
    expect(byId(els, 'e1').classes).toBe('error off')
    expect(byId(els, 'w1').data.label).toBe('1\u2002Overview')
    expect(byId(els, 'w2').data.label).toBe('2\u2002Deeper')
    expect(byId(els, 't1').data.label).toBe('')
  })

  it('marks the route, the current waypoint and everything else off', () => {
    const els = toElements(nodes, { selectedId: 'w2' })
    for (const id of ['r', 'w1', 't1', 'b1', 'w2', 'e-w1', 'e-t1', 'e-b1', 'e-w2']) {
      expect(byId(els, id).classes).toContain('route')
    }
    expect(byId(els, 'w2').classes).toContain('current')
    expect(byId(els, 'w1').classes).not.toContain('current')
    expect(byId(els, 'e1').classes).toContain('off')
    expect(byId(els, 'e-e1').classes).toBe('off err')
  })

  it('defaults the route to the most recent waypoint', () => {
    const els = toElements(nodes.map((n, i) => ({ ...n, created_at: `2026-01-01T00:00:0${i}Z` })))
    expect(byId(els, 'w2').classes).toContain('current')
    expect(byId(els, 'w1').classes).toContain('route')
    expect(byId(els, 'e1').classes).toBe('error off')
    expect(toElements(nodes, { selectedId: 'nope' })).toEqual(toElements(nodes))
  })

  it('sizes tool dots 2.4 (3 on route) and waypoints by descendants', () => {
    const els = toElements(nodes, { selectedId: 'w2' })
    expect(byId(els, 't1').data.size).toBe(6)
    expect(byId(els, 'w1').data.size as number).toBeGreaterThan(byId(els, 'w2').data.size as number)
    expect(byId(els, 'r').data.size).toBe(30)
  })

  it('pulses a running step and shows Queued on a queued one', () => {
    const run = toElements(nodes, { activeStep: { nodeId: 'w1', status: 'running' } })
    expect(byId(run, 'w1').classes).toContain('pulse')
    const q = toElements(nodes, { activeStep: { nodeId: 'r', status: 'queued' } })
    expect(byId(q, 'r').classes).toContain('queued')
    expect(byId(q, 'r').data.label).toBe('Start\nQueued')
  })

  it('is deterministic', () => {
    const o = { selectedId: 'w1' }
    expect(toElements(nodes, o)).toEqual(toElements(nodes, o))
  })
})

describe('fixedNodeConstraint', () => {
  it('pins each placed node at its position', () => {
    expect(fixedNodeConstraint([{ id: 'a', x: 1, y: 2 }])).toEqual([
      { nodeId: 'a', position: { x: 1, y: 2 } },
    ])
    expect(fixedNodeConstraint([])).toEqual([])
  })
})

describe('figureCounts', () => {
  it('counts marks by kind', () => {
    expect(figureCounts(nodes)).toEqual({ waypoints: 2, tools: 1, blocked: 1, errors: 1 })
  })

  it('numbers steps by their final node in created_at order, root and dots unnumbered', () => {
    const timed = nodes.map((n, i) => ({ ...n, created_at: `2026-01-01T00:00:0${i}Z` }))
    const nums = stepNumbers([...timed].reverse())
    const ends = timed.filter((n) => n.kind === 'waypoint' || n.kind === 'error')
    expect(ends.map((n) => nums.get(n.id))).toEqual(ends.map((_, i) => i + 1))
    for (const n of timed)
      if (n.kind === 'root' || n.kind === 'tool' || n.kind === 'blocked')
        expect(nums.has(n.id)).toBe(false)
  })
})

describe('graph style', () => {
  it('converts oklch tokens to rgb and passes others through', () => {
    expect(toRgb('oklch(100% 0 0)')).toBe('rgb(255,255,255)')
    expect(toRgb('#123456')).toBe('#123456')
  })
  it('builds a style without oklch strings', () => {
    expect(JSON.stringify(buildStyle())).not.toContain('oklch')
  })
})
