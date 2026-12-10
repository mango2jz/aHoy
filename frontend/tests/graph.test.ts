import { describe, expect, it } from 'vitest'
import { fixedNodeConstraint } from '../src/graph/pin'
import { buildStyle, toRgb } from '../src/graph/graph-style'
import {
  drawnAnchor,
  figureCounts,
  selectionAnchor,
  stepNumbers,
  toElements,
  type GraphNode,
  type GraphStep,
} from '../src/graph/to-elements'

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
  node('i', 'intake', 'r', { intake: { title: 'Prior knowledge' } }),
  node('w1', 'waypoint', 'i', { ...wp('Overview'), step_id: 's1' }),
  node('t1', 'tool', 'w1', { step_id: 's2' }),
  node('t2', 'tool', 't1', { step_id: 's2' }),
  node('w2', 'waypoint', 't2', { ...wp('Deeper'), step_id: 's2' }),
  node('b1', 'blocked', 'w2', { step_id: 's3' }),
  node('t3', 'tool', 'b1', { step_id: 's3' }),
  node('w3', 'waypoint', 't3', { ...wp('Zoom out'), step_id: 's3' }),
  node('e1', 'error', 'w3', { error: 'boom' }),
]
const failedCall = node('failed-call', 'tool', 'w2', { step_id: 's7' })
const failedEnd = node('failed-end', 'error', failedCall.id, { step_id: 's7', error: 'boom' })

const failed = (
  id: string,
  parent_node_id: string | null,
  extra?: Partial<GraphStep>,
): GraphStep => ({
  id,
  parent_node_id,
  status: 'error',
  wedge: 'deeper',
  error: 'boom',
  dismissed: false,
  ...extra,
})
const byId = (els: ReturnType<typeof toElements>, id: string) => els.find((e) => e.data.id === id)!

describe('toElements', () => {
  it('projects the stored node chain onto knowledge nodes and reconnects their edges', () => {
    const els = toElements(nodes)
    expect(els.filter((e) => e.group === 'nodes').map((e) => e.data.id)).toEqual([
      'r',
      'i',
      'w1',
      'w2',
      'w3',
    ])
    const edges = els.filter((e) => e.group === 'edges')
    expect(edges.map(({ data }) => [data.source, data.target])).toEqual([
      ['r', 'i'],
      ['i', 'w1'],
      ['w1', 'w2'],
      ['w2', 'w3'],
    ])
    expect(edges.map((e) => e.classes)).toEqual(Array(4).fill('route'))
    expect(els.some((e) => String(e.classes).split(' ').includes('err'))).toBe(false)
  })

  it('classes by kind and labels waypoints with step number and title', () => {
    const els = toElements(nodes, { selectedId: 'w2' })
    expect(byId(els, 'r').classes).toBe('root route')
    expect(byId(els, 'w1').classes).toBe('waypoint route')
    expect(byId(els, 'i').classes).toBe('intake route')
    expect(byId(els, 'i').data.label).toBe('Prior knowledge')
    expect(byId(els, 'w1').data.label).toBe('1\u2002Overview')
    expect(byId(els, 'w1').data.step).toBe(1)
    expect(byId(els, 'w1').data.canvasLabel).toMatch(/^[\u2063\s]+Overview$/)
    expect(byId(els, 'w2').data.label).toBe('2\u2002Deeper')
    expect(byId(els, 'w3').data.label).toBe('3\u2002Zoom out\n1 blocked')
  })

  it('marks the route through the call’s step waypoint', () => {
    const els = toElements(nodes, { selectedId: 'b1' })
    for (const id of ['r', 'i', 'w1', 'w2', 'e-i', 'e-w1', 'e-w2', 'e-w3']) {
      expect(byId(els, id).classes).toContain('route')
    }
    expect(byId(els, 'w2').classes).toBe('waypoint route')
    expect(byId(els, 'w3').classes).toBe('waypoint route current')
  })

  it('marks the ancestor route and leaves other branches off for a failed step call', () => {
    const els = toElements([...nodes, failedCall, failedEnd], { selectedId: failedCall.id })
    for (const id of ['r', 'i', 'w1', 'w2', 'e-i', 'e-w1', 'e-w2']) {
      expect(byId(els, id).classes).toContain('route')
    }
    expect(byId(els, 'w2').classes).toBe('waypoint route current')
    expect(byId(els, 'w1').classes).not.toContain('current')
    expect(byId(els, 'w3').classes).toBe('waypoint off')
    expect(byId(els, 'e-w3').classes).toBe('off')
  })

  it('reconnects a legacy waypoint through its error parent', () => {
    const legacy = node('legacy', 'waypoint', 'e1', wp('Legacy'))
    const els = toElements([...nodes, legacy], { selectedId: 'legacy' })
    expect(byId(els, 'e-legacy')).toMatchObject({
      data: { source: 'w3', target: 'legacy' },
      classes: 'route',
    })
  })

  it('defaults the route to the most recent waypoint', () => {
    const els = toElements(nodes.map((n, i) => ({ ...n, created_at: `2026-01-01T00:00:0${i}Z` })))
    expect(byId(els, 'w3').classes).toContain('current')
    expect(byId(els, 'w1').classes).toContain('route')
    expect(els.some((e) => e.data.id === 'e1')).toBe(false)
    expect(toElements(nodes, { selectedId: 'nope' })).toEqual(toElements(nodes))
  })

  it('sizes intake at 18 px and waypoints by descendants', () => {
    const els = toElements(nodes, { selectedId: 'w2' })
    expect(byId(els, 'i').data.size).toBe(18)
    expect(byId(els, 'w1').data.size as number).toBeGreaterThan(byId(els, 'w2').data.size as number)
    expect(byId(els, 'r').data.size).toBe(24)
  })

  it('pulses a running step and shows Queued on a queued one', () => {
    const run = toElements(nodes, { activeStep: { nodeId: 't2', status: 'running' } })
    expect(byId(run, 'w1').classes).toContain('pulse')
    const q = toElements(nodes, { activeStep: { nodeId: 'r', status: 'queued' } })
    expect(byId(q, 'r').classes).toContain('queued')
    expect(byId(q, 'r').data.label).toBe('Start\nQueued')
    for (const els of [run, q])
      expect(els.map((e) => e.data.id)).toEqual(toElements(nodes).map((e) => e.data.id))
  })

  it('stacks failures below blocked counts and ignores dismissed steps', () => {
    const steps = [
      failed('s4', 'w3'),
      failed('s5', 'e1', { status: 'interrupted' }),
      failed('s6', 'w3', { dismissed: true }),
      failed('legacy-parent', 'b1'),
    ]
    const els = toElements(nodes, { steps })
    const { data } = byId(els, 'w3')
    expect(data.label).toBe('3\u2002Zoom out\n1 blocked\n2 failed')
    expect((data.canvasLabel as string).trim().split('\n')).toHaveLength(3)
    expect(byId(els, 'w2').data.label).toBe('2\u2002Deeper\n1 failed')
  })

  it.each(['intake', 'overview'])('supersedes a failed %s when a newer step exists', (wedge) => {
    const first = failed('s1', null, { wedge })
    const later = failed('s2', null, { wedge, status: 'queued' })
    expect(byId(toElements(nodes, { steps: [first] }), 'r').data.label).toBe('Start\n1 failed')
    expect(byId(toElements(nodes, { steps: [first, later] }), 'r').data.label).toBe('Start')
  })

  it('is deterministic', () => {
    const o = { selectedId: 'w1' }
    expect(toElements(nodes, o)).toEqual(toElements(nodes, o))
  })
})

describe('drawnAnchor', () => {
  it.each([
    ['r', 'r'],
    ['i', 'i'],
    ['w2', 'w2'],
    ['t2', 'w1'],
    ['b1', 'w2'],
    ['e1', 'w3'],
  ])('anchors %s at %s', (id, anchor) => {
    expect(drawnAnchor(nodes, id)).toBe(anchor)
  })
})

describe('selectionAnchor', () => {
  it('anchors an Intake call at the intake node', () => {
    const intakeNodes = [
      node('root', 'root', null),
      node('call', 'tool', 'root', { step_id: 'intake-step' }),
      node('intake', 'intake', 'call', { step_id: 'intake-step' }),
    ]
    expect(selectionAnchor(intakeNodes, 'call')).toBe('intake')
  })
})

describe('fixedNodeConstraint', () => {
  it('pins each placed node at its position', () => {
    expect(
      fixedNodeConstraint([
        { id: 'a', x: 1, y: 2, kind: 'waypoint' },
        { id: 'b', x: 3, y: 4, kind: 'blocked' },
      ]),
    ).toEqual([{ nodeId: 'a', position: { x: 1, y: 2 } }])
    expect(fixedNodeConstraint([])).toEqual([])
  })
})

describe('figureCounts', () => {
  it('counts waypoints for the key', () => {
    expect(figureCounts(nodes)).toEqual({ waypoints: 3 })
  })

  it('numbers only waypoints in created_at order', () => {
    const timed = nodes.map((n, i) => ({ ...n, created_at: `2026-01-01T00:00:0${i}Z` }))
    const nums = stepNumbers([...timed].reverse())
    const ends = timed.filter((n) => n.kind === 'waypoint')
    expect(ends.map((n) => nums.get(n.id))).toEqual(ends.map((_, i) => i + 1))
    for (const n of timed) if (n.kind !== 'waypoint') expect(nums.has(n.id)).toBe(false)
  })
})

describe('graph style', () => {
  it('converts oklch tokens to rgb and passes others through', () => {
    expect(toRgb('oklch(100% 0 0)')).toBe('rgb(255,255,255)')
    expect(toRgb('#123456')).toBe('#123456')
  })
  it('builds a style without oklch strings', () => {
    expect(JSON.stringify(buildStyle())).not.toContain('oklch')
    expect(buildStyle()).toContainEqual({ selector: 'node.intake', style: { shape: 'diamond' } })
  })
  it('places the root ring centerline 5 px outside the disc', () => {
    expect(buildStyle()).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          selector: 'node',
          style: expect.objectContaining({ 'border-width': 2 }),
        }),
        expect.objectContaining({
          selector: 'node.root',
          style: expect.objectContaining({ 'outline-width': 1.2, 'outline-offset': 6.8 }),
        }),
      ]),
    )
  })
})
