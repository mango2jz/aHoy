import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useStep } from '../src/api/use-step'

class FakeES {
  static all: FakeES[] = []
  onmessage: ((e: MessageEvent<string>) => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  listeners = new Map<string, ((e: MessageEvent<string>) => void)[]>()
  url: string
  constructor(url: string) {
    this.url = url
    FakeES.all.push(this)
  }
  addEventListener(t: string, f: (e: MessageEvent<string>) => void): void {
    this.listeners.set(t, [...(this.listeners.get(t) ?? []), f])
  }
  close(): void {
    this.closed = true
  }
  emit(type: string, data: object): void {
    const ev = { data: JSON.stringify({ type, ...data }) } as MessageEvent<string>
    for (const f of this.listeners.get(type) ?? []) f(ev)
  }
}

const gnode = (id: string, kind = 'tool') => ({ id, kind, parent_id: null })

beforeEach(() => {
  FakeES.all = []
  vi.stubGlobal('EventSource', FakeES)
})
afterEach(() => vi.unstubAllGlobals())

describe('useStep', () => {
  it('does nothing without a step id', () => {
    const { result } = renderHook(() => useStep(null))
    expect(FakeES.all).toHaveLength(0)
    expect(result.current.done).toBe(false)
  })

  it('tracks status, pending tool and dedupes by seq', () => {
    const { result } = renderHook(() => useStep('st1'))
    const es = FakeES.all[0]!
    expect(es.url).toBe('/api/steps/st1/events')
    act(() => es.emit('status', { seq: 0, status: 'queued' }))
    expect(result.current.status).toBe('queued')
    act(() => es.emit('status', { seq: 0, status: 'running' }))
    act(() => es.emit('tool_started', { seq: 1, name: 'read_file', args: {}, why: '' }))
    expect(result.current.toolStarted).toBe('read_file')
    act(() => es.emit('tool_done', { seq: 2, node: gnode('n1') }))
    act(() => es.emit('tool_done', { seq: 2, node: gnode('n1') })) // replay
    expect(result.current.nodes.map((n) => n.id)).toEqual(['n1'])
    expect(result.current.toolStarted).toBeNull()
    expect(result.current.done).toBe(false)
  })

  it('closes on the final event and does not reconnect after it', () => {
    const { result } = renderHook(() => useStep('st1'))
    const es = FakeES.all[0]!
    act(() => es.emit('waypoint', { seq: 4, node: gnode('w', 'waypoint') }))
    expect(result.current.done).toBe(true)
    expect(result.current.status).toBe('done')
    expect(es.closed).toBe(true)
    act(() => es.onerror?.())
    expect(FakeES.all).toHaveLength(1)
  })

  it('stops reconnecting when a closed step finishes replaying', () => {
    const { result } = renderHook(() => useStep('st1'))
    const es = FakeES.all[0]!
    act(() => es.emit('status', { seq: 0, status: 'done' }))
    act(() => es.onerror?.())
    expect(es.closed).toBe(true)
    expect(result.current.done).toBe(true)
  })

  it('keeps the connection on an error mid-step and closes on unmount', () => {
    const { unmount } = renderHook(() => useStep('st1'))
    const es = FakeES.all[0]!
    act(() => es.emit('status', { seq: 0, status: 'running' }))
    act(() => es.onerror?.())
    expect(es.closed).toBe(false)
    unmount()
    expect(es.closed).toBe(true)
  })
})
