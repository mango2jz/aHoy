import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { api, ApiError, getIfChanged, limitMessage, type ResponseBody } from '../api/client'
import { useStep, type StepState } from '../api/use-step'
import { GraphView, type GraphHandle } from '../graph/graph-view'
import { NodeList } from '../graph/node-list'
import { AvatarMenu } from '../app/avatar-menu'
import { useMediaQuery } from '../app/use-media-query'
import { ModeSwitch, nextMode } from '../app/mode-switch'
import { RemoteBadge, RepoCrumb, TopBar } from '../app/top-bar'
import { ShareControl } from '../app/share-control'
import { ViewerBar } from '../app/viewer-mode'
import { useSettings } from '../settings/use-settings'
import { SidePanel } from '../panel/side-panel'
import { nodeTitle, stepNumbers, type ActiveStep, type GraphNode } from '../graph/to-elements'
import { Wheel } from '../wheel/wheel'
import type { SteerChoice } from '../wheel/wedges'
import type { Point } from '../wheel/use-hold-gesture'

type Detail = ResponseBody<'/api/sessions/{id}', 'get'>

/** Steps started elsewhere (another tab, curl) are picked up by re-fetching this often. */
export const READY_POLL_MS = 3000

const OPEN = new Set(['queued', 'running'])
const NARROW = '(max-width: 1099px)'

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
  const limit = limitMessage(e)
  if (limit) return limit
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

/** The API caps allow_command at 2000 characters; longer commands could only 422. */
const MAX_ALLOW_COMMAND = 2000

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
  // Below 1100px the reading panel is a sheet over the chart (DESIGN.md "Narrow window").
  const narrow = useMediaQuery(NARROW)
  const [panelOpen, setPanelOpen] = useState(true)
  const panelToggle = useRef<HTMLButtonElement>(null)
  const select = useCallback((nodeId: string) => {
    setSelectedId(nodeId)
    setPanelOpen(true)
  }, [])

  const follow = useCallback((stepId: string, parent?: string) => {
    if (parent) setSteerParents((p) => (p[stepId] ? p : { ...p, [stepId]: parent }))
    if (followed.current.has(stepId)) return
    followed.current.add(stepId)
    setFollowing((f) => [...f, stepId])
    setOrder((o) => [...o, stepId])
  }, [])

  // Bumped by every successful sharing PUT: a poll that started before it carries the old
  // `shared` (and a stale ETag), so its response is dropped.
  const shareGen = useRef(0)

  const load = useCallback((): Promise<void> => {
    const gen = shareGen.current
    return getIfChanged('/api/sessions/{id}', { path: { id } }, etags.current.get(id) ?? null)
      .then((r) => {
        if (gen !== shareGen.current) return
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
        const ended = new Set(merged.steps.filter((st) => !OPEN.has(st.status)).map((st) => st.id))
        setFollowing((f) => (f.some((x) => ended.has(x)) ? f.filter((x) => !ended.has(x)) : f))
      })
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 404) {
          // Access is gone (unshared, deleted, repo access lost): drop the page, stop the
          // polls (they need `detail`) and close every step stream (their followers unmount).
          detailRef.current = null
          setDetail(null)
          setFollowing([])
          setFailed('notfound')
        } else setFailed('unavailable')
      })
  }, [id, follow])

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
  const { settings, error: settingsError, save } = useSettings(isOwner)
  const mode = settings?.mode
  const wheelOpen = wheel !== null

  // Shift+Tab cycles the command mode (spec/sandbox.md US7), but only with focus on the page
  // body or the chart itself, never inside an input, dialog, the reading panel or any other
  // control: there it keeps meaning "focus backward" (recorded deviation, plan D2).
  useEffect(() => {
    if (!isOwner || mode === undefined || wheelOpen) return
    const onKey = (e: KeyboardEvent): void => {
      if (e.key !== 'Tab' || !e.shiftKey || e.ctrlKey || e.altKey || e.metaKey) return
      if (e.defaultPrevented) return
      const t = e.target
      const onBody = t === document.body || t === document.documentElement
      const onChart = t instanceof Element && t.classList.contains('graph-canvas')
      if (!onBody && !onChart) return
      e.preventDefault()
      save({ mode: nextMode(mode) })
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [isOwner, mode, wheelOpen, save])

  const setShared = useCallback(
    async (shared: boolean): Promise<void> => {
      const r = await api.put('/api/sessions/{id}/sharing', { path: { id }, body: { shared } })
      shareGen.current += 1
      // The ETag of the old detail no longer matches the server's; the next poll refetches.
      etags.current.delete(id)
      setDetail((d) => {
        const next = d ? { ...d, shared: r.shared } : d
        detailRef.current = next
        return next
      })
    },
    [id],
  )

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
    (body: SteerChoice) => {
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
  // Allow blocked… needs the owner, a waypoint, a blocked node in that waypoint's own step,
  // and Safe mode (pre-authorization only works there). Same data as the "N blocked" badge.
  const blockedCommands =
    wheelNode?.kind === 'waypoint' && wheelNode.step_id && mode === 'safe'
      ? [
          ...new Set(
            nodes
              .filter((n) => n.kind === 'blocked' && n.step_id === wheelNode.step_id)
              .map((n) => n.blocked?.command ?? '')
              .filter((c) => c !== '' && c.length <= MAX_ALLOW_COMMAND),
          ),
        ]
      : []
  return (
    <div className="session-page">
      <TopBar
        crumb={
          <RepoCrumb repo={detail.repo_full_name} sha={detail.commit_sha} branch={detail.ref} />
        }
      >
        {isOwner ? (
          <ShareControl sessionId={id} shared={detail.shared} onToggle={setShared} />
        ) : null}
        {isOwner && settings ? (
          // Document sessions (none yet) pass `disabledReason={NO_COMMANDS_TIP}` here.
          <ModeSwitch mode={settings.mode} onChange={(m) => save({ mode: m })} />
        ) : null}
        <RemoteBadge />
        {isOwner && settings ? <span className="model quiet">{settings.model}</span> : null}
        {narrow ? (
          <button
            ref={panelToggle}
            type="button"
            className="iconbtn panel-toggle"
            aria-expanded={panelOpen}
            aria-controls="reading-panel"
            aria-label={panelOpen ? 'Hide reading panel' : 'Show reading panel'}
            onClick={() => setPanelOpen((o) => !o)}
          >
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <rect x="2" y="2.5" width="12" height="11" rx="1.5" />
              <path d="M10 2.5v11" />
            </svg>
          </button>
        ) : null}
        <span className="owner">{me !== null ? <AvatarMenu me={{ login: me }} /> : null}</span>
      </TopBar>
      {me !== null && !isOwner ? <ViewerBar owner={detail.owner} /> : null}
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
              onSelect={select}
              onHold={isOwner ? onHold : undefined}
              wheelOpen={wheel !== null}
            />
            <NodeList
              nodes={nodes}
              selectedId={selectedId}
              onSelect={select}
              onSteer={isOwner ? onKeySteer : undefined}
              status={latest?.status ?? null}
              toolStarted={latest?.toolStarted ?? null}
            />
            {settingsError ? (
              <p role="alert" className="steer-error err-text">
                Couldn't change the command mode. It is back to the saved one.
              </p>
            ) : null}
            {steerError ? (
              <p role="alert" className="steer-error err-text">
                {steerError}
              </p>
            ) : null}
          </div>
          <div
            id="reading-panel"
            className="panel-slot"
            data-open={!narrow || panelOpen}
            inert={narrow && !panelOpen}
            onKeyDown={(e) => {
              if (!narrow || e.key !== 'Escape' || e.defaultPrevented) return
              setPanelOpen(false)
              panelToggle.current?.focus()
            }}
          >
            <SidePanel
              sessionId={id}
              node={selected}
              repo={detail.repo_full_name}
              sha={sha}
              nodes={nodes}
              onSelect={select}
              steering={
                wheel && wheelNode ? { step: stepNumbers(nodes).get(wheelNode.id) ?? null } : null
              }
            />
          </div>
        </div>
      )}
      {following.map((stepId) => (
        <StepFollower key={stepId} stepId={stepId} onChange={onStep} />
      ))}
      {wheel && wheelNode ? (
        <Wheel
          center={wheel.center}
          nextMoves={wheelNode.kind === 'waypoint' ? (wheelNode.waypoint?.next_moves ?? []) : []}
          blockedCommands={blockedCommands}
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
