// @vitest-environment jsdom
import { createElement } from 'react'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { components } from '../src/api/schema'
import type { GraphNode } from '../src/graph/to-elements'
import { MapContents, mapItems } from '../src/map/knowledge-map'

afterEach(cleanup)

const root: GraphNode = {
  id: 'root',
  session_id: 's',
  parent_id: null,
  step_id: null,
  kind: 'root',
  model: '',
  created_at: '2026-12-08T00:00:00Z',
}
function waypoint(id: string, parent_id: string): GraphNode {
  return {
    ...root,
    id,
    parent_id,
    kind: 'waypoint',
    waypoint: {
      title: id,
      summary: '',
      key_points: [],
      refs: [],
      confidence: 'medium',
      next_moves: [],
      open_questions: [`Question ${id}`],
      assumptions: [`Assumption ${id}`],
    },
  }
}
type Claim = components['schemas']['ClaimOut']
const statuses: Claim['status'][] = [
  'validated',
  'passed_once',
  'declared_known',
  'declared_unsure',
  'declared_unknown',
  'challenged',
  'unassessed',
]
const claims: Claim[] = statuses.map((status, alias_no) => ({
  id: status,
  alias_no,
  status,
  origin_node_id: 'a',
  origin: 'key_point',
  session_id: 's',
  key_point_index: alias_no,
  text: `Claim ${status}`,
  kind: 'key_point',
  event_ids: [],
  load_bearing: false,
  created_at: root.created_at,
}))
const nodes = [root, waypoint('a', 'root'), waypoint('b', 'a'), waypoint('sibling', 'a')]

it('keeps question and assumption entries on the selected path', () => {
  const map = mapItems(nodes, 'b', claims)
  expect(map.questions.map((item) => item.nodeId)).toEqual(['a', 'b'])
  expect(map.assumptions.map((item) => item.nodeId)).toEqual(['a', 'b'])
  expect(map.known.map((claim) => claim.status)).toEqual(statuses.slice(0, 3))
  expect(map.gaps.map((claim) => claim.status)).toEqual(statuses.slice(3, 6))
  expect(map.unassessed.map((claim) => claim.status)).toEqual(['unassessed'])
})

it('shows neutral status glyphs, coverage and links to the responsible nodes', () => {
  const onSelect = vi.fn()
  render(
    createElement(MapContents, {
      nodeId: 'b',
      nodes,
      claims,
      onSelect,
      coverage: {
        read: [{ id: 'read', title: 'Read', node_id: 'a' }],
        unread: [
          { id: 'unread', title: 'Unread file', node_id: null },
          { id: 'unread-with-node', title: 'Unread section', node_id: 'b' },
        ],
        truncated: false,
      },
    }),
  )
  const known = screen.getByRole('heading', { name: 'Known knowns' }).parentElement!
  expect(within(known).getByText('Validated').textContent).toContain('●')
  expect(within(known).getByText('Passed once').textContent).toContain('◐')
  expect(within(known).getByText('Declared known').textContent).toContain('○')
  expect(screen.getByRole('meter').getAttribute('value')).toBe('1')
  expect(screen.getByText('1 / 3 read')).toBeTruthy()
  expect(screen.getByText('Unread file').tagName).toBe('SPAN')
  expect(screen.getByRole('list', { name: 'Not read on this path' }).textContent).toContain(
    'Unread file',
  )
  fireEvent.click(screen.getByRole('button', { name: 'Claim validated' }))
  fireEvent.click(screen.getByRole('button', { name: 'Question b' }))
  fireEvent.click(screen.getByRole('button', { name: 'Unread section' }))
  expect(onSelect.mock.calls).toEqual([['a'], ['b'], ['b']])
})
