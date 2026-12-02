import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { api, ApiError, getIfChanged, type ResponseBody } from '../api/client'
import { useStep, type StepState } from '../api/use-step'
import { GraphView, type GraphHandle } from '../graph/graph-view'
import { NodeList } from '../graph/node-list'
import { AvatarMenu } from '../app/avatar-menu'
import { TopBar } from '../app/top-bar'
import { SidePanel } from '../panel/side-panel'
import { nodeTitle, stepNumbers, type ActiveStep, type GraphNode } from '../graph/to-elements'
import { Wheel } from '../wheel/wheel'
import type { Point } from '../wheel/use-hold-gesture'

type Detail = ResponseBody<'/api/sessions/{id}', 'get'>

/** Steps started elsewhere (another tab, curl) are picked up by re-fetching this often. */
export const READY_POLL_MS = 3000

const OPEN = new Set(['queued', 'running'])

interface WheelState {
  nodeId: string
  center: Point
  openedBy: 'pointer' | 'keyboard'
  opener: HTMLElement
}

/** Follows one step's SSE stream (one EventSource) and reports every change up. */
function StepFollower({
  stepId,
  onChange,
}: {
  stepId: string
  onChange: (stepId: string, s: StepState) => void
}): null {
  const s = useStep(stepId)
  useEffect(() => {
    onChange(stepId, s)
  }, [stepId, s, onChange])
  return null
}

/** Graph nodes are append-only, so a late (older) response must never drop nodes or reopen steps. */
function merge(prev: Detail | null, next: Detail): Detail {
  if (!prev || prev.id !== next.id) return next
  const have = new Set(next.nodes.map((n) => n.id))
  const nodes = [...next.nodes, ...prev.nodes.filter((n) => !have.has(n.id))]
  const before = new Map(prev.steps.map((st) => [st.id, st]))
  const steps = next.steps.map((st) => {
    const old = before.get(st.id)
    return old && !OPEN.has(old.status) && OPEN.has(st.status) ? old : st
  })
  const listed = new Set(steps.map((st) => st.id))
  for (const st of prev.steps) if (!listed.has(st.id)) steps.push(st)
  // Nothing new (same node ids, same step statuses): keep the old object so an idle poll
  // re-renders nothing and never touches Cytoscape. Nodes are append-only, so equal counts
  // after the union mean the same ids.
  const prevStatus = new Map(prev.steps.map((st) => [st.id, st.status]))
  const same =
    nodes.length === prev.nodes.length &&
    steps.length === prev.steps.length &&
    steps.every((st) => prevStatus.get(st.id) === st.status) &&
    next.status === prev.status &&
    next.status_reason === prev.status_reason &&
    next.shared === prev.shared
  return same ? prev : { ...next, nodes, steps }
}

function steerErrorText(e: unknown): string {
  if (!(e instanceof ApiError)) return "Couldn't steer: the server can't be reached."
  switch (e.reason) {
    case 'bad_parent':
      return "Couldn't steer: this node can't be steered."
    case 'session_not_ready':
      return "Couldn't steer: the session isn't ready."
    default:
      return `Couldn't steer: ${e.reason ?? `error ${e.status}`}.`
  }
}

export function SessionPage({ id }: { id: string }): ReactElement {
  const [detail, setDetail] = useState<Detail | null>(null)
  // The latest merged detail, so a response is merged (and its open steps followed) at once.
  const detailRef = useRef<Detail | null>(null)
  // The last ETag per session id, sent as If-None-Match so an idle poll gets a bodiless 304.
  const etags = useRef(new Map<string, string>())
  const [failed, setFailed] = useState<'notfound' | 'unavailable' | null>(null)
  const retried = useRef(false)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [me, setMe] = useState<string | null>(null)
  // Steps being followed now (one StepFollower each), in the order they were first seen.
  const [following, setFollowing] = useState<string[]>([])
  // Every step id ever followed: a step is never followed twice, whoever saw it first.
  const followed = useRef(new Set<string>())
  const [order, setOrder] = useState<string[]>([])
  const [live, setLive] = useState<Record<string, StepState>>({})
  const [steerParents, setSteerParents] = useState<Record<string, string>>({})
  const [wheel, setWheel] = useState<WheelState | null>(null)
  const restoreFocus = useRef<HTMLElement | null>(null)
  const [steerError, setSteerError] = useState<string | null>(null)
  const graph = useRef<GraphHandle>(null)

  const follow = useCallback((stepId: string, parent?: string) => {
    if (parent) setSteerParents((p) => (p[stepId] ? p : { ...p, [stepId]: parent }))
    if (followed.current.has(stepId)) return
    followed.current.add(stepId)
    setFollowing((f) => [...f, stepId])
    setOrder((o) => [...o, stepId])
  }, [])

  const load = useCallback(
    (): Promise<void> =>
      getIfChanged('/api/sessions/{id}', { path: { id } }, etags.current.get(id) ?? null)
        .then((r) => {
          setFailed(null)
          if (r.notModified) return // unchanged: keep the state as is, nothing re-renders
          const d = r.data
          if (r.etag) etags.current.set(id, r.etag)
          else etags.current.delete(id)
          const merged = merge(detailRef.current, d)
          detailRef.current = merged
          setDetail(merged)
          for (const st of merged.steps) if (OPEN.has(st.status)) follow(st.id)
          // A step the server lists as finished is no longer followed, even if its stream
          // never delivered the final event (it closed for good).
          const ended = new Set(
            merged.steps.filter((st) => !OPEN.has(st.status)).map((st) => st.id),
          )
          setFollowing((f) => (f.some((x) => ended.has(x)) ? f.filter((x) => !ended.has(x)) : f))
        })
        .catch((e: unknown) =>
          setFailed(e instanceof ApiError && e.status === 404 ? 'notfound' : 'unavailable'),
        ),
    [id, follow],
  )

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    let alive = true
    api
      .get('/api/me')
      .then((m) => {
        if (alive) setMe(m.login)
      })
      .catch(() => undefined) // 401 redirects inside the client; no login means no wheel
    return () => {
      alive = false
    }
  }, [])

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

  // While ready and visible, re-fetch so steps started elsewhere are followed too.
  const ready = detail?.status === 'ready'
  useEffect(() => {
    if (!ready) return
    let t: ReturnType<typeof setInterval> | null = null
    const sync = (now: boolean): void => {
      const visible = document.visibilityState === 'visible'
      if (visible && t === null) {
        // Back from hidden: catch up at once, then resume the interval.
        if (now) void load()
        t = setInterval(() => void load(), READY_POLL_MS)
      }
      if (!visible && t !== null) {
        clearInterval(t)
        t = null
      }
    }
    const onVisibility = (): void => sync(true)
    sync(false)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      if (t !== null) clearInterval(t)
    }
  }, [ready, load])

  const onStep = useCallback(
    (stepId: string, s: StepState) => {
      setLive((cur) => (cur[stepId] === s ? cur : { ...cur, [stepId]: s }))
      if (s.done) {
        setFollowing((f) => f.filter((x) => x !== stepId))
        void load()
      }
    },
    [load],
  )

  const nodes = useMemo<GraphNode[]>(() => {
    const out = [...(detail?.nodes ?? [])]
    const have = new Set(out.map((n) => n.id))
    for (const stepId of order) {
      for (const n of live[stepId]?.nodes ?? []) {
        if (have.has(n.id)) continue
        have.add(n.id)
        out.push(n)
      }
    }
    return out
  }, [detail, live, order])

  const activeSteps = useMemo<ActiveStep[]>(() => {
    const rootId = nodes.find((n) => n.kind === 'root')?.id
    const out: ActiveStep[] = []
    for (const stepId of following) {
      const s = live[stepId]
      if (s?.done) continue
      const listed = detail?.steps.find((st) => st.id === stepId)
      // The server's finished status wins over a stale live `running`.
      if (listed && !OPEN.has(listed.status)) continue
      const status = s?.status ?? listed?.status ?? 'queued'
      if (status !== 'queued' && status !== 'running') continue
      const target = steerParents[stepId] ?? listed?.parent_node_id ?? rootId
      if (target) out.push({ nodeId: target, status })
    }
    return out
  }, [following, live, detail, steerParents, nodes])

  // The status announced to screen readers: the most recently followed step's.
  // As in activeSteps, a finished status from the server wins over a stale live one.
  const latest = useMemo(() => {
    const stepId = order[order.length - 1]
    if (!stepId) return undefined
    const s = live[stepId]
    const listed = detail?.steps.find((st) => st.id === stepId)
    if (listed && !OPEN.has(listed.status) && (!s || !s.done)) {
      return { status: listed.status, toolStarted: null }
    }
    return s
  }, [order, live, detail])

  const isOwner = me !== null && detail !== null && detail.owner.toLowerCase() === me.toLowerCase()

  const openWheel = useCallback(
    (nodeId: string, center: Point, openedBy: WheelState['openedBy'], opener: HTMLElement) => {
      setSteerError(null)
      setWheel({ nodeId, center, openedBy, opener })
    },
    [],
  )
  const onHold = useCallback(
    (nodeId: string, point: Point, opener: HTMLElement) =>
      openWheel(nodeId, point, 'pointer', opener),
    [openWheel],
  )
  const onKeySteer = useCallback(
    (nodeId: string, opener: HTMLElement) => {
      const center = graph.current?.centerOf(nodeId) ?? {
        x: window.innerWidth / 2,
        y: window.innerHeight / 2,
      }
      openWheel(nodeId, center, 'keyboard', opener)
    },
    [openWheel],
  )

  const closeWheel = useCallback(() => {
    if (wheel) restoreFocus.current = wheel.opener
    setWheel(null)
  }, [wheel])

  useEffect(() => {
    if (wheel) return
    const el = restoreFocus.current
    restoreFocus.current = null
    if (el?.isConnected) el.focus()
  }, [wheel])

  const wheelNodeId = wheel?.nodeId
  const onChoose = useCallback(
    (body: { wedge: string; instruction: string }) => {
      if (!wheelNodeId) return
      closeWheel()
      // No client-side dedupe: two quick steers on one node are two siblings.
      api
        .post('/api/sessions/{id}/steer', {
          path: { id },
          body: { parent_id: wheelNodeId, ...body },
        })
        .then((r) => {
          setSteerError(null)
          follow(r.step_id, wheelNodeId)
        })
        .catch((e: unknown) => setSteerError(steerErrorText(e)))
    },
    [id, wheelNodeId, closeWheel, follow],
  )

  if (failed && !detail) {
    return (
      <div className="screen-page">
        <TopBar />
        <main className="page-note">
          <p role="alert" className="err-text">
            {failed === 'notfound' ? 'Session not found.' : "Couldn't load the session."}
          </p>
          {failed === 'unavailable' ? (
            <button
              type="button"
              className="btn quiet"
              onClick={() => {
                setFailed(null)
                void load()
              }}
            >
              Retry
            </button>
          ) : null}
          <p>
            <a className="link" href="/">
              Back to sessions
            </a>
          </p>
        </main>
      </div>
    )
  }
  if (!detail) {
    return (
      <div className="screen-page">
        <TopBar />
        <main className="page-note">
          <p>Loading...</p>
        </main>
      </div>
    )
  }
  const sha = detail.commit_sha.slice(0, 7)
  const selected = nodes.find((n) => n.id === selectedId) ?? null
  const wheelNode = wheel && isOwner ? nodes.find((n) => n.id === wheel.nodeId) : undefined
  return (
    <div className="session-page">
      <TopBar
        crumb={
          <span className="repo">
            <b>{detail.repo_full_name}</b>
            <code title={`Pinned to commit ${detail.commit_sha} (from ${detail.ref})`}>
              @ {sha}
            </code>
          </span>
        }
      >
        <span className="remote" title="Everything in the context is sent to Google.">
          <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M4.5 12.5h7a3 3 0 0 0 .4-5.97A4.25 4.25 0 0 0 3.7 7.6 2.5 2.5 0 0 0 4.5 12.5Z" />
            <path d="M8 11V7.2M6.3 8.8 8 7.1l1.7 1.7" />
          </svg>
          Remote: <strong>Gemini</strong>
        </span>
        <span className="owner">{me !== null ? <AvatarMenu me={{ login: me }} /> : null}</span>
      </TopBar>
      {detail.status === 'preparing' ? (
        <p role="status" className="page-note">
          Preparing {detail.repo_full_name} @ {sha}…
        </p>
      ) : detail.status === 'failed' ? (
        <p role="alert" className="page-note err-text">
          Session failed: {detail.status_reason ?? 'unknown error'}
        </p>
      ) : (
        <div className="session-body">
          <div className="session-main">
            <GraphView
              ref={graph}
              nodes={nodes}
              selectedId={selectedId}
              activeSteps={activeSteps}
              onSelect={setSelectedId}
              onHold={isOwner ? onHold : undefined}
            />
            <NodeList
              nodes={nodes}
              selectedId={selectedId}
              onSelect={setSelectedId}
              onSteer={isOwner ? onKeySteer : undefined}
              status={latest?.status ?? null}
              toolStarted={latest?.toolStarted ?? null}
            />
            {steerError ? (
              <p role="alert" className="steer-error err-text">
                {steerError}
              </p>
            ) : null}
          </div>
          <SidePanel
            sessionId={id}
            node={selected}
            repo={detail.repo_full_name}
            sha={sha}
            nodes={nodes}
            onSelect={setSelectedId}
            steering={
              wheel && wheelNode ? { step: stepNumbers(nodes).get(wheelNode.id) ?? null } : null
            }
          />
        </div>
      )}
      {following.map((stepId) => (
        <StepFollower key={stepId} stepId={stepId} onChange={onStep} />
      ))}
      {wheel && wheelNode ? (
        <Wheel
          center={wheel.center}
          nextMoves={wheelNode.kind === 'waypoint' ? (wheelNode.waypoint?.next_moves ?? []) : []}
          allowBlocked={false}
          openedBy={wheel.openedBy}
          onChoose={onChoose}
          onCancel={closeWheel}
          nodeLabel={nodeTitle(wheelNode)}
          stepNumber={stepNumbers(nodes).get(wheelNode.id)}
        />
      ) : null}
    </div>
  )
}
