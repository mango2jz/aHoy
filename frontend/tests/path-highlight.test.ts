import { describe, expect, it } from 'vitest'
import { routeTo } from '../src/graph/path-highlight'

// r -> w1 -> t1 -> b1 -> w2 -> w3 ; w1 -> t2 (sibling dot) -> w4 ; r -> w5
const nodes = [
  { id: 'r', parent_id: null },
  { id: 'w1', parent_id: 'r' },
  { id: 't1', parent_id: 'w1' },
  { id: 'b1', parent_id: 't1' },
  { id: 'w2', parent_id: 'b1' },
  { id: 'w3', parent_id: 'w2' },
  { id: 't2', parent_id: 'w1' },
  { id: 'w4', parent_id: 't2' },
  { id: 'w5', parent_id: 'r' },
]

describe('routeTo', () => {
  it('walks a linear path to the root', () => {
    expect([...routeTo(nodes.slice(0, 2), 'w1')].sort()).toEqual(['r', 'w1'])
  })
  it('excludes sibling branches', () => {
    const route = routeTo(nodes, 'w3')
    expect(route.has('w5')).toBe(false)
    expect(route.has('w4')).toBe(false)
  })
  it('includes the tool and blocked dots on the path', () => {
    const route = routeTo(nodes, 'w3')
    for (const id of ['r', 'w1', 't1', 'b1', 'w2', 'w3']) expect(route.has(id)).toBe(true)
  })
  it('excludes the dots of a sibling branch', () => {
    expect(routeTo(nodes, 'w3').has('t2')).toBe(false)
    const other = routeTo(nodes, 'w4')
    expect(other.has('t2')).toBe(true)
    expect(other.has('t1')).toBe(false)
  })
  it('returns an empty set for an unknown id', () => {
    expect(routeTo(nodes, 'nope').size).toBe(0)
  })
  it('returns just the root for the root', () => {
    expect([...routeTo(nodes, 'r')]).toEqual(['r'])
  })
  it('survives a cycle', () => {
    const cyc = [
      { id: 'a', parent_id: 'b' },
      { id: 'b', parent_id: 'a' },
    ]
    expect([...routeTo(cyc, 'a')].sort()).toEqual(['a', 'b'])
  })
})
