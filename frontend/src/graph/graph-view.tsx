import cytoscape, { type Core } from 'cytoscape'
import fcose from 'cytoscape-fcose'
import {
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactElement,
  type Ref,
} from 'react'
import { HOLD_MS, useHoldGesture, type Point } from '../wheel/use-hold-gesture'
import { fixedNodeConstraint, pulseAllowed } from './pin'
import { FigureKey } from './figure-key'
import { buildStyle, LABEL_FONT_SIZE, LABEL_HALO, LABEL_LINE_HEIGHT } from './graph-style'
import {
  figureCounts,
  toElements,
  type ActiveStep,
  type GraphNode,
  type GraphStep,
} from './to-elements'

let registered = false
function register(): void {
  if (registered) return
  registered = true
  cytoscape.use(fcose)
}

function fitCapped(core: Core): void {
  core.fit(undefined, 40)
  if (core.zoom() > 1) {
    core.zoom(1)
    core.center()
  }
}

const LAYOUT = {
  name: 'fcose',
  animate: false,
  fit: false,
  padding: 40,
  nodeDimensionsIncludeLabels: true,
  nodeRepulsion: 6500,
  idealEdgeLength: 90,
} as const

const DRAGGABLE = new Set<GraphNode['kind']>(['root', 'waypoint'])

const HOLD_RING_GAP = 7

interface Ring {
  x: number
  y: number
  r: number
}

function HoldRing({ x, y, r }: Ring): ReactElement {
  const el = useRef<SVGCircleElement>(null)
  const c = 2 * Math.PI * r
  useLayoutEffect(() => {
    const circle = el.current
    if (!circle) return
    circle.getBoundingClientRect()
    circle.style.strokeDashoffset = '0'
  }, [])
  return (
    <svg className="hold-ring-layer" aria-hidden="true">
      <circle
        ref={el}
        className="hold-ring"
        cx={x}
        cy={y}
        r={r}
        strokeDasharray={c}
        strokeDashoffset={c}
        style={{ transitionDuration: `${HOLD_MS}ms` }}
      />
    </svg>
  )
}

const STEERABLE = new Set<GraphNode['kind']>(['waypoint'])

function positionCaptions(core: Core, captions: SVGSVGElement | null): void {
  if (!captions) return
  const zoom = core.zoom()
  for (const group of captions.children) {
    const node = core.getElementById(group.getAttribute('data-node-id') ?? '')
    if (node.empty()) continue
    const { x } = node.renderedPosition()
    const { x1, y1, y2 } = node.renderedBoundingBox({ includeNodes: false, includeOverlays: false })
    const pad = (LABEL_HALO + 3) * zoom
    const y = y2 - pad
    group.setAttribute('transform', `translate(${x},${y}) scale(${zoom})`)
    const number = group.querySelector('.graph-step-number')
    if (number) {
      number.setAttribute('x', String((x1 + pad - x) / zoom))
      number.setAttribute('y', String((y1 + pad - y) / zoom + LABEL_FONT_SIZE))
    }
    group.removeAttribute('visibility')
  }
}

declare global {
  interface Window {
    __ahoyNodePos?: (nodeId: string) => Point | null
  }
}

export interface GraphHandle {
  centerOf(nodeId: string): Point | null
}

interface Props {
  nodes: GraphNode[]
  selectedId: string | null
  activeSteps: readonly ActiveStep[]
  steps?: readonly GraphStep[] | undefined
  onSelect: (nodeId: string) => void
  onHold?: ((nodeId: string, point: Point, opener: HTMLElement) => void) | undefined
  wheelOpen?: boolean
  ref?: Ref<GraphHandle>
}

export function GraphView({
  nodes,
  selectedId,
  activeSteps,
  steps,
  onSelect,
  onHold,
  wheelOpen = false,
  ref,
}: Props): ReactElement {
  const host = useRef<HTMLDivElement>(null)
  const captions = useRef<SVGSVGElement>(null)
  const cy = useRef<Core | null>(null)
  const elements = useMemo(
    () => toElements(nodes, { selectedId, activeSteps, steps }),
    [nodes, selectedId, activeSteps, steps],
  )
  const onSelectRef = useRef(onSelect)
  const onHoldRef = useRef(onHold)
  const laidOut = useRef(false)
  const holdNode = useRef<string | null>(null)
  const swallowTap = useRef(false)
  const [ring, setRing] = useState<(Ring & { key: number }) | null>(null)
  const ringSeq = useRef(0)
  const [dragging, setDragging] = useState(false)

  useEffect(() => {
    onSelectRef.current = onSelect
    onHoldRef.current = onHold
  }, [onSelect, onHold])

  useEffect(() => {
    if (import.meta.env.MODE === 'production') return
    const pos = (nodeId: string): Point | null => {
      const core = cy.current
      const el = host.current
      if (!core || !el) return null
      const node = core.getElementById(nodeId)
      if (node.empty()) return null
      const p = node.renderedPosition()
      const rect = el.getBoundingClientRect()
      return { x: rect.left + p.x, y: rect.top + p.y }
    }
    window.__ahoyNodePos = pos
    return () => {
      if (window.__ahoyNodePos === pos) delete window.__ahoyNodePos
    }
  }, [])

  useImperativeHandle(
    ref,
    () => ({
      centerOf(nodeId: string): Point | null {
        const core = cy.current
        const el = host.current
        if (!core || !el) return null
        const node = core.getElementById(nodeId)
        if (node.empty()) return null
        const p = node.renderedPosition()
        if (p.x < 0 || p.y < 0 || p.x > core.width() || p.y > core.height()) return null
        const rect = el.getBoundingClientRect()
        return { x: rect.left + p.x, y: rect.top + p.y }
      },
    }),
    [],
  )

  const hold = useHoldGesture({
    onStart: () => {
      const core = cy.current
      const id = holdNode.current
      if (!core || !id) return
      const node = core.getElementById(id)
      if (node.empty()) return
      const p = node.renderedPosition()
      const r = node.renderedWidth() / 2 + HOLD_RING_GAP * core.zoom()
      ringSeq.current += 1
      setRing({ x: p.x, y: p.y, r, key: ringSeq.current })
    },
    onOpen: (point) => {
      setRing(null)
      const id = holdNode.current
      holdNode.current = null
      const el = host.current
      if (!id || !el || !onHoldRef.current) return
      swallowTap.current = true
      onHoldRef.current(id, point, el)
    },
    onCancel: () => {
      setRing(null)
      holdNode.current = null
    },
  })

  const steerableAt = (clientX: number, clientY: number): string | null => {
    const core = cy.current
    const el = host.current
    if (!core || !el) return null
    const rect = el.getBoundingClientRect()
    const x = clientX - rect.left
    const y = clientY - rect.top
    let best: string | null = null
    let bestArea = Infinity
    core.nodes().forEach((n) => {
      if (!STEERABLE.has(n.data('kind') as GraphNode['kind'])) return
      const b = n.renderedBoundingBox({ includeLabels: false, includeOverlays: false })
      if (x < b.x1 || x > b.x2 || y < b.y1 || y > b.y2) return
      const area = b.w * b.h
      if (area < bestArea) {
        best = n.id()
        bestArea = area
      }
    })
    return best
  }

  useEffect(() => {
    register()
    const core = cytoscape({
      container: host.current,
      style: buildStyle(),
      autoungrabify: false,
      userPanningEnabled: true,
      userZoomingEnabled: true,
      minZoom: 0.2,
      maxZoom: 3,
    })
    core.on('tap', 'node', (e) => {
      if (swallowTap.current) {
        swallowTap.current = false
        return
      }
      onSelectRef.current(e.target.id() as string)
    })
    core.on('mouseover', 'node', (e) => {
      if (host.current && e.target.grabbable()) host.current.style.cursor = 'grab'
    })
    core.on('mouseout', 'node', () => {
      if (host.current) host.current.style.cursor = ''
    })
    core.on('grab', 'node', () => setDragging(true))
    core.on('free', 'node', () => setDragging(false))
    core.on('render', () => positionCaptions(core, captions.current))
    core.on('dragfree', 'node', () => {
      swallowTap.current = true
      setTimeout(() => {
        swallowTap.current = false
      }, 0)
    })
    cy.current = core
    const resized =
      typeof ResizeObserver === 'undefined'
        ? null
        : new ResizeObserver(() => {
            if (!core.destroyed()) core.resize()
          })
    if (host.current) resized?.observe(host.current)
    return () => {
      resized?.disconnect()
      core.destroy()
      cy.current = null
      laidOut.current = false
    }
  }, [])

  useEffect(() => {
    const core = cy.current
    if (!core) return
    let added = 0
    const pinned = fixedNodeConstraint(
      core.nodes().map((n) => ({
        id: n.id(),
        kind: n.data('kind') as GraphNode['kind'],
        ...n.position(),
      })),
    )
    core.batch(() => {
      for (const el of elements) {
        const id = el.data.id as string
        const existing = core.getElementById(id)
        if (existing.empty()) {
          if (el.group === 'nodes' && laidOut.current) {
            const parentId = el.data.parentId as string | null
            const parent = parentId ? core.getElementById(parentId) : undefined
            if (parent && !parent.empty()) {
              const pp = parent.position()
              el.position = { x: pp.x + 30 + Math.random() * 20, y: pp.y + 30 + Math.random() * 20 }
            }
          }
          const made = core.add(el)
          if (el.group === 'nodes') {
            added++
            if (!DRAGGABLE.has(el.data.kind as GraphNode['kind'])) made.ungrabify()
          }
        } else {
          existing.data(el.data)
          existing.classes((el.classes as string | undefined) ?? '')
        }
      }
    })
    if (added > 0) {
      core
        .layout({
          ...LAYOUT,
          randomize: !laidOut.current,
          ...(laidOut.current && pinned.length > 0 ? { fixedNodeConstraint: pinned } : {}),
        } as cytoscape.LayoutOptions)
        .run()
      if (!laidOut.current) fitCapped(core)
      laidOut.current = true
    }
    positionCaptions(core, captions.current)
  }, [elements])

  const pulseKey = useMemo(() => {
    return elements
      .filter((el) => el.group === 'nodes' && String(el.classes).split(' ').includes('pulse'))
      .map((el) => el.data.id)
      .sort()
      .join(' ')
  }, [elements])
  useEffect(() => {
    const core = cy.current
    if (!pulseKey || !core || !pulseAllowed()) return
    let stopped = false
    const pulsing = pulseKey
      .split(' ')
      .map((id) => core.getElementById(id))
      .filter((n) => !n.empty())
    for (const node of pulsing) {
      const grow = (): void => {
        if (stopped) return
        node.animate({ style: { 'outline-width': 6 } }, { duration: 500, complete: shrink })
      }
      const shrink = (): void => {
        if (stopped) return
        node.animate({ style: { 'outline-width': 2 } }, { duration: 500, complete: grow })
      }
      grow()
    }
    return () => {
      stopped = true
      if (!core.destroyed()) {
        for (const node of pulsing) {
          node.stop(true)
          node.removeStyle('outline-width')
        }
      }
    }
  }, [pulseKey])

  useEffect(() => {
    cy.current?.autoungrabify(wheelOpen)
  }, [wheelOpen])

  const counts = useMemo(() => figureCounts(nodes), [nodes])
  const zoomBy = (factor: number): void => {
    const core = cy.current
    if (!core) return
    core.zoom({
      level: core.zoom() * factor,
      renderedPosition: { x: core.width() / 2, y: core.height() / 2 },
    })
  }

  return (
    <div className="graph-stage">
      <div
        className={`graph-canvas${dragging ? ' is-dragging' : ''}`}
        ref={host}
        role="presentation"
        tabIndex={-1}
        onPointerDown={(ev) => {
          swallowTap.current = false
          if (!onHoldRef.current || ev.button !== 0) return
          const id = steerableAt(ev.clientX, ev.clientY)
          if (!id) return
          const prev = holdNode.current
          holdNode.current = id
          if (!hold.onPointerDown(ev)) holdNode.current = prev
        }}
        onPointerMove={hold.onPointerMove}
        onPointerUp={(ev) => {
          setRing(null)
          hold.onPointerUp(ev)
        }}
        onPointerCancel={(ev) => {
          setRing(null)
          hold.onPointerCancel(ev)
        }}
      />
      <svg
        ref={captions}
        className="hold-ring-layer"
        style={{ overflow: 'hidden', fontSize: 'var(--fs-caption)', paintOrder: 'stroke' }}
        textAnchor="middle"
        stroke="var(--chart)"
        strokeWidth={LABEL_HALO}
        strokeLinejoin="round"
      >
        {elements.map(({ data, group }) => {
          const { id, step, onRoute, blockedCount, failedCount } = data
          if (group !== 'nodes' || (step === null && !blockedCount && !failedCount)) return null
          return (
            <g key={id} data-node-id={id} visibility="hidden">
              {step !== null ? (
                <text
                  className="num graph-step-number"
                  dominantBaseline="text-after-edge"
                  textAnchor="start"
                  fill={onRoute ? 'var(--route)' : 'var(--ink-3)'}
                >
                  {step}
                </text>
              ) : null}
              {blockedCount ? (
                <text y={failedCount ? -LABEL_LINE_HEIGHT : 0} fill="var(--ink-3)">
                  <tspan className="num">{blockedCount}</tspan> blocked
                </text>
              ) : null}
              {failedCount ? (
                <text fill="var(--red)">
                  <tspan className="num">{failedCount}</tspan> failed
                </text>
              ) : null}
            </g>
          )
        })}
      </svg>
      {ring ? <HoldRing key={ring.key} x={ring.x} y={ring.y} r={ring.r} /> : null}
      <FigureKey counts={counts} />
      <div className="graph-tools">
        <button type="button" className="iconbtn" aria-label="Zoom out" onClick={() => zoomBy(0.8)}>
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3.5 8h9" />
          </svg>
        </button>
        <button type="button" className="iconbtn" aria-label="Zoom in" onClick={() => zoomBy(1.25)}>
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M8 3.5v9M3.5 8h9" />
          </svg>
        </button>
        <button
          type="button"
          className="iconbtn"
          aria-label="Fit chart to view"
          onClick={() => cy.current && fitCapped(cy.current)}
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10" />
          </svg>
        </button>
      </div>
    </div>
  )
}
