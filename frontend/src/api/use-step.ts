import { useEffect, useState } from 'react'
import type { components } from './schema'

type GraphNode = components['schemas']['GraphNode']
type StepEvent = components['schemas']['StepEventMessage']
export type StepStatus = components['schemas']['StatusEvent']['status']

export interface StepState {
  status: StepStatus | null
  nodes: GraphNode[]
  toolStarted: string | null
  done: boolean
}

const EMPTY: StepState = { status: null, nodes: [], toolStarted: null, done: false }
const TERMINAL: StepStatus[] = ['done', 'error', 'interrupted']

/** Subscribe to a step's SSE stream. EventSource resumes with Last-Event-ID; seqs dedupe replays. */
export function useStep(stepId: string | null): StepState {
  const [state, setState] = useState<{ id: string | null; s: StepState }>({ id: null, s: EMPTY })

  useEffect(() => {
    if (!stepId) return
    const seen = new Set<number>()
    let final = false
    let terminalStatus = false
    const es = new EventSource(`/api/steps/${encodeURIComponent(stepId)}/events`)
    const update = (f: (s: StepState) => StepState): void =>
      setState((cur) => ({ id: stepId, s: f(cur.id === stepId ? cur.s : EMPTY) }))
    const finish = (): void => {
      es.close()
      update((s) => ({ ...s, toolStarted: null, done: true }))
    }

    es.onmessage = (ev: MessageEvent<string>): void => {
      let msg: StepEvent
      try {
        msg = JSON.parse(ev.data) as StepEvent
      } catch {
        return
      }
      if (msg.seq > 0) {
        if (seen.has(msg.seq)) return
        seen.add(msg.seq)
      }
      switch (msg.type) {
        case 'status':
          if (TERMINAL.includes(msg.status)) terminalStatus = true
          update((s) => ({ ...s, status: msg.status }))
          break
        case 'queued':
          update((s) => ({ ...s, status: 'queued' }))
          break
        case 'tool_started':
          update((s) => ({ ...s, status: 'running', toolStarted: msg.name }))
          break
        case 'tool_done':
        case 'blocked':
          // Not drawn on the canvas, but kept: the waypoint panel lists the step's calls.
          update((s) => addNode({ ...s, status: 'running' }, msg.node))
          break
        case 'waypoint':
        case 'intake': // T53 renders the intake node; here it only ends the step
        case 'error':
          // `done` makes the session page refetch; a failure's notice comes from its step row.
          final = true
          update((s) =>
            addNode({ ...s, status: msg.type === 'error' ? 'error' : 'done' }, msg.node),
          )
          finish()
          break
      }
    }
    // The server names each event type, so listen for those as well as unnamed messages.
    for (const t of [
      'status',
      'queued',
      'tool_started',
      'tool_done',
      'blocked',
      'waypoint',
      'intake',
      'error',
    ]) {
      es.addEventListener(t, es.onmessage as EventListener)
    }
    es.onerror = (): void => {
      // The server closes the stream after the final event (or after replaying a closed step);
      // EventSource would reconnect, so stop it.
      if (final || terminalStatus) finish()
    }
    return () => es.close()
  }, [stepId])

  return stepId && state.id === stepId ? state.s : EMPTY
}

function addNode(s: StepState, node: GraphNode): StepState {
  if (s.nodes.some((n) => n.id === node.id)) return { ...s, toolStarted: null }
  return { ...s, nodes: [...s.nodes, node], toolStarted: null }
}
