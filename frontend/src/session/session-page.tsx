import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { api, ApiError, type ResponseBody } from '../api/client'
import { useStep } from '../api/use-step'
import { GraphView } from '../graph/graph-view'
import { NodeList } from '../graph/node-list'
import { SidePanel } from '../panel/side-panel'
import type { ActiveStep, GraphNode } from '../graph/to-elements'

type Detail = ResponseBody<'/api/sessions/{id}', 'get'>

export function SessionPage({ id }: { id: string }): ReactElement {
  const [detail, setDetail] = useState<Detail | null>(null)
  const [failed, setFailed] = useState<'notfound' | 'unavailable' | null>(null)
  const retried = useRef(false)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [finished, setFinished] = useState<ReadonlySet<string>>(new Set())

  const load = useCallback(
    (): Promise<void> =>
      api
        .get('/api/sessions/{id}', { path: { id } })
        .then((d) => {
          setFailed(null)
          setDetail(d)
        })
        .catch((e: unknown) =>
          setFailed(e instanceof ApiError && e.status === 404 ? 'notfound' : 'unavailable'),
        ),
    [id],
  )

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (failed !== 'unavailable' || retried.current) return
    retried.current = true
    const t = setTimeout(() => void load(), 2000)
    return () => clearTimeout(t)
  }, [failed, load])

  const preparing = detail?.status === 'preparing'
  useEffect(() => {
    if (!preparing) return
    const t = setInterval(() => void load(), 1000)
    return () => clearInterval(t)
  }, [preparing, load])

  const openStep = detail?.steps.find(
    (s) => (s.status === 'queued' || s.status === 'running') && !finished.has(s.id),
  )
  const live = useStep(openStep?.id ?? null)

  const stepId = openStep?.id
  useEffect(() => {
    if (live.done && stepId) {
      void load().then(() => setFinished((f) => new Set(f).add(stepId)))
    }
  }, [live.done, stepId, load])

  const nodes = useMemo<GraphNode[]>(() => {
    const base = detail?.nodes ?? []
    const have = new Set(base.map((n) => n.id))
    return [...base, ...live.nodes.filter((n) => !have.has(n.id))]
  }, [detail, live.nodes])

  const activeStep = useMemo<ActiveStep | null>(() => {
    if (!openStep || live.done) return null
    const status = live.status ?? openStep.status
    if (status !== 'queued' && status !== 'running') return null
    const target = openStep.parent_node_id ?? nodes.find((n) => n.kind === 'root')?.id
    return target ? { nodeId: target, status } : null
  }, [openStep, live.status, live.done, nodes])

  if (failed && !detail) {
    return (
      <main>
        <p role="alert">
          {failed === 'notfound' ? 'Session not found.' : "Couldn't load the session."}
        </p>
        {failed === 'unavailable' ? (
          <button
            onClick={() => {
              setFailed(null)
              void load()
            }}
          >
            Retry
          </button>
        ) : null}
        <a href="/">Back to sessions</a>
      </main>
    )
  }
  if (!detail) {
    return (
      <main>
        <p>Loading...</p>
      </main>
    )
  }
  const sha = detail.commit_sha.slice(0, 7)
  const selected = nodes.find((n) => n.id === selectedId) ?? null
  return (
    <div className="session-page">
      <header className="session-header">
        <a href="/">Back to sessions</a>
        <h1>
          {detail.repo_full_name} @ {sha}
        </h1>
      </header>
      {detail.status === 'preparing' ? (
        <p role="status">
          Preparing {detail.repo_full_name} @ {sha}…
        </p>
      ) : detail.status === 'failed' ? (
        <p role="alert">Session failed: {detail.status_reason ?? 'unknown error'}</p>
      ) : (
        <div className="session-body">
          <div className="session-main">
            <GraphView
              nodes={nodes}
              selectedId={selectedId}
              activeStep={activeStep}
              onSelect={setSelectedId}
            />
            <NodeList
              nodes={nodes}
              selectedId={selectedId}
              onSelect={setSelectedId}
              status={live.status}
              toolStarted={live.toolStarted}
            />
          </div>
          <SidePanel sessionId={id} node={selected} repo={detail.repo_full_name} sha={sha} />
        </div>
      )}
    </div>
  )
}
