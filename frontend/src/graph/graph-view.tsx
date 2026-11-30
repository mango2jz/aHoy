import cytoscape, { type Core, type StylesheetJsonBlock } from 'cytoscape'
import fcose from 'cytoscape-fcose'
import { useEffect, useRef, type ReactElement } from 'react'
import { fixedNodeConstraint, pulseAllowed } from './pin'
import { toElements, type ActiveStep, type GraphNode } from './to-elements'

let registered = false
function register(): void {
  if (registered) return
  registered = true
  cytoscape.use(fcose)
}

const STYLE: StylesheetJsonBlock[] = [
  {
    selector: 'node',
    style: {
      'background-color': '#4a6fd8',
      label: 'data(label)',
      'font-size': 12,
      'text-wrap': 'wrap',
      'text-max-width': '120px',
      'text-valign': 'bottom',
      'text-margin-y': 4,
      color: '#1c1c1e',
      width: 12,
      height: 12,
    },
  },
  { selector: 'node.root', style: { width: 8, height: 8, 'background-color': '#999' } },
  { selector: 'node.waypoint', style: { width: 36, height: 36, 'background-color': '#1f4fd8' } },
  { selector: 'node.tool', style: { width: 10, height: 10, 'background-color': '#7fa0f0' } },
  { selector: 'node.blocked', style: { width: 10, height: 10, 'background-color': '#9a9a9a' } },
  { selector: 'node.error', style: { width: 24, height: 24, 'background-color': '#d62f2f' } },
  {
    selector: 'edge',
    style: { width: 1.5, 'line-color': '#b8b8c0', 'curve-style': 'straight' },
  },
  { selector: 'edge.on-path', style: { 'line-color': '#1f4fd8', width: 2.5 } },
  { selector: '.dimmed', style: { opacity: 0.2 } },
  { selector: 'node.on-path', style: { 'border-width': 2, 'border-color': '#0b2a8a' } },
  { selector: 'node.pulse', style: { 'border-width': 4, 'border-color': '#f0a020' } },
  { selector: 'node.queued', style: { 'border-width': 3, 'border-color': '#9a9a9a' } },
]

interface Props {
  nodes: GraphNode[]
  selectedId: string | null
  activeStep: ActiveStep | null
  onSelect: (nodeId: string) => void
}

/** Cytoscape + fcose canvas. New elements are added incrementally; existing ones keep their place. */
export function GraphView({ nodes, selectedId, activeStep, onSelect }: Props): ReactElement {
  const host = useRef<HTMLDivElement>(null)
  const cy = useRef<Core | null>(null)
  const onSelectRef = useRef(onSelect)
  const laidOut = useRef(false)

  useEffect(() => {
    onSelectRef.current = onSelect
  }, [onSelect])

  useEffect(() => {
    register()
    const core = cytoscape({
      container: host.current,
      style: STYLE,
      autoungrabify: true,
      userPanningEnabled: true,
      userZoomingEnabled: true,
      minZoom: 0.2,
      maxZoom: 3,
    })
    core.on('tap', 'node', (e) => onSelectRef.current(e.target.id() as string))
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
    const els = toElements(nodes, { selectedId, activeStep })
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
          fit: !laidOut.current,
          padding: 40,
          // Old nodes keep their positions on updates.
          ...(laidOut.current && pinned.length > 0 ? { fixedNodeConstraint: pinned } : {}),
        } as cytoscape.LayoutOptions)
        .run()
      laidOut.current = true
    }
  }, [nodes, selectedId, activeStep])

  const pulseId = activeStep?.status === 'running' ? activeStep.nodeId : null
  useEffect(() => {
    const core = cy.current
    if (!pulseId || !core || !pulseAllowed()) return
    const node = core.getElementById(pulseId)
    if (node.empty()) return
    let stopped = false
    const grow = (): void => {
      if (stopped) return
      node.animate({ style: { 'border-width': 9 } }, { duration: 500, complete: shrink })
    }
    const shrink = (): void => {
      if (stopped) return
      node.animate({ style: { 'border-width': 3 } }, { duration: 500, complete: grow })
    }
    grow()
    return () => {
      stopped = true
      if (!core.destroyed()) {
        node.stop(true)
        node.removeStyle('border-width')
      }
    }
  }, [pulseId, nodes])

  return <div className="graph-canvas" ref={host} role="presentation" />
}
