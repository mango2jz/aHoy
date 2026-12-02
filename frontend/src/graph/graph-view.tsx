import cytoscape, { type Core } from 'cytoscape'
import fcose from 'cytoscape-fcose'
import { useEffect, useImperativeHandle, useMemo, useRef, type ReactElement, type Ref } from 'react'
import { useHoldGesture, type Point } from '../wheel/use-hold-gesture'
import { fixedNodeConstraint, pulseAllowed } from './pin'
import { FigureKey } from './figure-key'
import { buildStyle } from './graph-style'
import {
  activeByNode,
  figureCounts,
  toElements,
  type ActiveStep,
  type GraphNode,
} from './to-elements'

let registered = false
function register(): void {
  if (registered) return
  registered = true
  cytoscape.use(fcose)
}

/** Fit the whole chart, but never zoom in past 1:1 (labels and marks keep the sketch's size). */
function fitCapped(core: Core): void {
  core.fit(undefined, 40)
  if (core.zoom() > 1) {
    core.zoom(1)
    core.center()
  }
}

/** Kinds a hold opens the wheel on (the steer API's parent rule). */
const STEERABLE = new Set<GraphNode['kind']>(['waypoint', 'error'])

declare global {
  interface Window {
    /** Dev/test only (stripped from production builds): a node's viewport position, for E2E. */
    __ahoyNodePos?: (nodeId: string) => Point | null
  }
}

export interface GraphHandle {
  /** Viewport (client) position of a node's centre, or null when it is not on screen. */
  centerOf(nodeId: string): Point | null
}

interface Props {
  nodes: GraphNode[]
  selectedId: string | null
  activeSteps: readonly ActiveStep[]
  onSelect: (nodeId: string) => void
  /** A hold (>=300 ms, <6 px) on a waypoint or error node; omitted for viewers. */
  onHold?: ((nodeId: string, point: Point, opener: HTMLElement) => void) | undefined
  ref?: Ref<GraphHandle>
}

/** Cytoscape + fcose canvas. New elements are added incrementally; existing ones keep their place. */
export function GraphView({
  nodes,
  selectedId,
  activeSteps,
  onSelect,
  onHold,
  ref,
}: Props): ReactElement {
  const host = useRef<HTMLDivElement>(null)
  const cy = useRef<Core | null>(null)
  const onSelectRef = useRef(onSelect)
  const onHoldRef = useRef(onHold)
  const laidOut = useRef(false)
  // The node a pending hold started on, and whether the tap that ends an opened hold is ignored.
  const holdNode = useRef<string | null>(null)
  const swallowTap = useRef(false)

  useEffect(() => {
    onSelectRef.current = onSelect
    onHoldRef.current = onHold
  }, [onSelect, onHold])

  // E2E hook, non-production builds only: read-only node positions, never the Cytoscape instance.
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
    onOpen: (point) => {
      const id = holdNode.current
      holdNode.current = null
      const el = host.current
      if (!id || !el || !onHoldRef.current) return
      // The release that follows belongs to the wheel; don't let Cytoscape read it as a tap.
      swallowTap.current = true
      onHoldRef.current(id, point, el)
    },
    onCancel: () => {
      holdNode.current = null
    },
  })

  /** The steerable node under a client point, by rendered bounds (labels excluded). */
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
      autoungrabify: true,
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
    cy.current = core
    return () => {
      core.destroy()
      cy.current = null
      laidOut.current = false
    }
  }, [])

  useEffect(() => {
    const core = cy.current
    if (!core) return
    const els = toElements(nodes, { selectedId, activeSteps })
    let added = 0
    const pinned = fixedNodeConstraint(core.nodes().map((n) => ({ id: n.id(), ...n.position() })))
    core.batch(() => {
      for (const el of els) {
        const id = el.data.id as string
        const existing = core.getElementById(id)
        if (existing.empty()) {
          if (el.group === 'nodes' && laidOut.current) {
            // Start a new node next to its parent so the update layout barely moves anything.
            const parent = nodes.find((n) => n.id === id)?.parent_id
            const pp = parent ? core.getElementById(parent).position() : undefined
            if (pp)
              el.position = { x: pp.x + 30 + Math.random() * 20, y: pp.y + 30 + Math.random() * 20 }
          }
          core.add(el)
          if (el.group === 'nodes') added++
        } else {
          existing.data(el.data)
          existing.classes((el.classes as string | undefined) ?? '')
        }
      }
    })
    if (added > 0) {
      core
        .layout({
          name: 'fcose',
          animate: false,
          randomize: !laidOut.current,
          fit: false,
          padding: 40,
          // Old nodes keep their positions on updates.
          ...(laidOut.current && pinned.length > 0 ? { fixedNodeConstraint: pinned } : {}),
        } as cytoscape.LayoutOptions)
        .run()
      if (!laidOut.current) fitCapped(core)
      laidOut.current = true
    }
  }, [nodes, selectedId, activeSteps])

  // Only a change in which present nodes pulse restarts the pulse; new node arrays don't.
  const pulseKey = useMemo(() => {
    const present = new Set(nodes.map((n) => n.id))
    return [...activeByNode(activeSteps)]
      .filter(([id, st]) => st === 'running' && present.has(id))
      .map(([id]) => id)
      .sort()
      .join(' ')
  }, [activeSteps, nodes])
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
        className="graph-canvas"
        ref={host}
        role="presentation"
        // Focus returns here when a wheel opened by a hold closes.
        tabIndex={-1}
        onPointerDown={(ev) => {
          swallowTap.current = false
          if (!onHoldRef.current || ev.button !== 0) return
          // Only a hold on a waypoint or error node is ours; the background still pans.
          const id = steerableAt(ev.clientX, ev.clientY)
          if (!id) return
          // A second pointer during a hold is refused and must not retarget it.
          if (hold.onPointerDown(ev)) holdNode.current = id
        }}
        onPointerMove={hold.onPointerMove}
        onPointerUp={hold.onPointerUp}
        onPointerCancel={hold.onPointerCancel}
      />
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
