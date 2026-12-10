import { useEffect, useId, useState, type ReactElement } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'
import { routeTo } from '../graph/path-highlight'
import type { GraphNode } from '../graph/to-elements'
import './knowledge-map.css'

type Claim = components['schemas']['ClaimOut']
type Coverage = components['schemas']['CoverageOut']
type Item = { id: string; text: string; nodeId: string | null }

const STATUS: Record<Claim['status'], readonly [string, string]> = {
  validated: ['●', 'Validated'],
  passed_once: ['◐', 'Passed once'],
  declared_known: ['○', 'Declared known'],
  declared_unsure: ['?', 'Declared unsure'],
  declared_unknown: ['?', 'Declared unknown'],
  challenged: ['×', 'Challenged'],
  unassessed: ['–', 'Unassessed'],
}

export function mapItems(nodes: GraphNode[], nodeId: string, claims: Claim[]) {
  const byId = new Map(nodes.map((node) => [node.id, node]))
  const route = [...routeTo(nodes, nodeId)].reverse()
  const entries = (field: 'open_questions' | 'assumptions'): Item[] =>
    route.flatMap((id) =>
      (byId.get(id)?.waypoint?.[field] ?? []).map((text, index) => ({
        id: `${id}-${index}`,
        text,
        nodeId: id,
      })),
    )
  return {
    known: claims.filter(
      ({ status }) =>
        status === 'validated' || status === 'passed_once' || status === 'declared_known',
    ),
    gaps: claims.filter(
      ({ status }) =>
        status === 'declared_unsure' || status === 'declared_unknown' || status === 'challenged',
    ),
    unassessed: claims.filter(({ status }) => status === 'unassessed'),
    questions: entries('open_questions'),
    assumptions: entries('assumptions'),
  }
}

export function MapContents({
  nodes,
  nodeId,
  claims,
  coverage,
  onSelect,
}: {
  nodes: GraphNode[]
  nodeId: string
  claims: Claim[]
  coverage: Coverage
  onSelect: (id: string) => void
}): ReactElement {
  const { known, gaps, unassessed, questions, assumptions } = mapItems(nodes, nodeId, claims)
  const total = coverage.read.length + coverage.unread.length
  const unreadId = useId()
  const link = (text: string, id: string | null): ReactElement =>
    id ? (
      <button className="link" type="button" onClick={() => onSelect(id)}>
        {text}
      </button>
    ) : (
      <span>{text}</span>
    )
  const claimRow = (claim: Claim): ReactElement => {
    const [glyph, label] = STATUS[claim.status]
    return (
      <li key={claim.id}>
        {link(claim.text, claim.origin_node_id)}
        <span className="claim-status">
          <span aria-hidden="true">{glyph}</span> {label}
        </span>
      </li>
    )
  }
  const itemRow = (item: Item): ReactElement => (
    <li key={item.id}>{link(item.text, item.nodeId)}</li>
  )

  return (
    <>
      <div className="knowledge-grid">
        <section>
          <h2>Known knowns</h2>
          {known.length ? (
            <ul>{known.map(claimRow)}</ul>
          ) : (
            <p className="quiet">No known claims.</p>
          )}
        </section>
        <section>
          <h2>Known unknowns</h2>
          {gaps.length || questions.length ? (
            <ul>
              {gaps.map(claimRow)}
              {questions.map(itemRow)}
            </ul>
          ) : (
            <p className="quiet">No open gaps.</p>
          )}
        </section>
        <section>
          <h2>Unknown knowns</h2>
          {assumptions.length ? (
            <ul>{assumptions.map(itemRow)}</ul>
          ) : (
            <p className="quiet">No assumptions surfaced.</p>
          )}
        </section>
        <section>
          <h2>Unknown unknowns</h2>
          <p className="num">
            {coverage.read.length} / {total} read
          </p>
          {total ? (
            <meter aria-label="Source coverage" max={total} value={coverage.read.length} />
          ) : null}
          {coverage.unread.length ? (
            <>
              <p className="map-sublabel" id={unreadId}>
                Not read on this path
              </p>
              <ul aria-labelledby={unreadId}>
                {coverage.unread.map((item) =>
                  itemRow({ id: item.id, nodeId: item.node_id, text: item.title }),
                )}
              </ul>
            </>
          ) : null}
        </section>
      </div>
      {unassessed.length ? (
        <section>
          <h2>Unassessed claims</h2>
          <ul>{unassessed.map(claimRow)}</ul>
        </section>
      ) : null}
    </>
  )
}

export function KnowledgeMap({
  id,
  nodeId,
  nodes,
  onSelect,
}: {
  id: string
  nodeId: string
  nodes: GraphNode[]
  onSelect: (id: string) => void
}): ReactElement {
  const [data, setData] = useState<{ claims: Claim[]; coverage: Coverage } | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let live = true
    const options = { path: { id }, query: { node_id: nodeId } }
    Promise.all([
      api.get('/api/sessions/{id}/claims', options),
      api.get('/api/sessions/{id}/coverage', options),
    ])
      .then(([claims, coverage]) => {
        if (live) setData({ claims, coverage })
      })
      .catch(() => {
        if (live) setFailed(true)
      })
    return () => {
      live = false
    }
  }, [id, nodeId, attempt])

  return (
    <section className="panel-body knowledge-map" id="knowledge-map" aria-label="Knowledge map">
      <h1>Knowledge map</h1>
      {data ? (
        <MapContents nodes={nodes} nodeId={nodeId} onSelect={onSelect} {...data} />
      ) : failed ? (
        <p role="alert" className="err-text">
          Could not load the knowledge map.{' '}
          <button
            type="button"
            className="link"
            onClick={() => {
              setFailed(false)
              setAttempt(attempt + 1)
            }}
          >
            Retry
          </button>
        </p>
      ) : (
        <p role="status">Loading knowledge map…</p>
      )}
    </section>
  )
}
