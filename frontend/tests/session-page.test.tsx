import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'

vi.mock('../src/graph/graph-view', () => ({ GraphView: () => <div data-testid="graph" /> }))

class FakeES {
  static all: FakeES[] = []
  onmessage: ((e: MessageEvent<string>) => void) | null = null
  onerror: (() => void) | null = null
  listeners = new Map<string, ((e: MessageEvent<string>) => void)[]>()
  url: string
  constructor(url: string) {
    this.url = url
    FakeES.all.push(this)
  }
  addEventListener(t: string, f: (e: MessageEvent<string>) => void): void {
    this.listeners.set(t, [...(this.listeners.get(t) ?? []), f])
  }
  close(): void {}
  emit(type: string, data: object): void {
    const ev = { data: JSON.stringify({ type, ...data }) } as MessageEvent<string>
    for (const f of this.listeners.get(type) ?? []) f(ev)
  }
}

const fetchMock = vi.fn<typeof fetch>()
const json = (body: unknown): Response =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })

const err = (status: number): Response =>
  new Response(JSON.stringify({ detail: 'x' }), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

const base = {
  id: 's1',
  repo_id: 7,
  repo_full_name: 'fixture/demo',
  ref: 'main',
  commit_sha: 'abcdef1234567890',
  created_at: '2026-01-01T00:00:00Z',
  owner: 'alice',
  private: true,
  shared: false,
  status_reason: null,
  nodes: [],
  steps: [],
}

beforeEach(() => {
  fetchMock.mockReset()
  FakeES.all = []
  vi.stubGlobal('EventSource', FakeES)
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('session page', () => {
  it('polls while preparing, then shows the graph nodes', { timeout: 10_000 }, async () => {
    const node = {
      id: 'w1',
      kind: 'waypoint',
      parent_id: null,
      waypoint: { title: 'Mock answer' },
    }
    fetchMock
      .mockResolvedValueOnce(json({ ...base, status: 'preparing' }))
      .mockResolvedValueOnce(json({ ...base, status: 'preparing' }))
      .mockResolvedValue(json({ ...base, status: 'ready', nodes: [node] }))
    render(<App pathname="/s/s1" />)
    expect((await screen.findByRole('status')).textContent).toContain(
      'Preparing fixture/demo @ abcdef1',
    )
    expect(await screen.findByTestId('graph', {}, { timeout: 4000 })).toBeTruthy()
    expect(screen.getByText('Mock answer')).toBeTruthy()
    const calls = fetchMock.mock.calls.length
    await new Promise((r) => setTimeout(r, 1500))
    expect(fetchMock.mock.calls.length).toBe(calls) // polling stopped
  })

  it('shows the failure reason', async () => {
    fetchMock.mockResolvedValue(json({ ...base, status: 'failed', status_reason: 'clone failed' }))
    render(<App pathname="/s/s1" />)
    expect((await screen.findByRole('alert')).textContent).toContain('clone failed')
  })

  it('shows not found on 404', async () => {
    fetchMock.mockResolvedValue(err(404))
    render(<App pathname="/s/s1" />)
    expect((await screen.findByRole('alert')).textContent).toContain('Session not found')
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('offers Retry on 503 and recovers', async () => {
    fetchMock.mockResolvedValueOnce(err(503)).mockResolvedValue(json({ ...base, status: 'ready' }))
    render(<App pathname="/s/s1" />)
    expect((await screen.findByRole('alert')).textContent).toContain("Couldn't load")
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByTestId('graph')).toBeTruthy()
  })

  it('retries once automatically after 2 s', { timeout: 10_000 }, async () => {
    fetchMock.mockResolvedValueOnce(err(503)).mockResolvedValue(json({ ...base, status: 'ready' }))
    render(<App pathname="/s/s1" />)
    expect(await screen.findByTestId('graph', {}, { timeout: 4000 })).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('shows only the new session after navigating /s/a -> /s/b', async () => {
    const mk = (title: string) => ({
      id: title,
      kind: 'waypoint',
      parent_id: null,
      waypoint: { title },
    })
    fetchMock.mockImplementation((url) =>
      Promise.resolve(
        json({
          ...base,
          status: 'ready',
          nodes: [mk(String(url).endsWith('/a') ? 'A node' : 'B node')],
        }),
      ),
    )
    render(<App />)
    act(() => {
      window.history.pushState(null, '', '/s/a')
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    expect(await screen.findByText('A node')).toBeTruthy()
    act(() => {
      window.history.pushState(null, '', '/s/b')
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    expect(await screen.findByText('B node')).toBeTruthy()
    expect(screen.queryByText('A node')).toBeNull()
    window.history.replaceState(null, '', '/')
  })

  it('merges live step nodes with the refetch by id', async () => {
    const root = { id: 'r', kind: 'root', parent_id: null }
    const tool = { id: 't1', kind: 'tool', parent_id: 'r', tool: { name: 'read_file' } }
    const wp = { id: 'w1', kind: 'waypoint', parent_id: 't1', waypoint: { title: 'Live answer' } }
    fetchMock
      .mockResolvedValueOnce(
        json({
          ...base,
          status: 'ready',
          nodes: [root],
          steps: [{ id: 'st1', status: 'running', parent_node_id: null }],
        }),
      )
      .mockResolvedValue(
        json({
          ...base,
          status: 'ready',
          nodes: [root, tool, wp],
          steps: [{ id: 'st1', status: 'done', parent_node_id: null }],
        }),
      )
    render(<App pathname="/s/s1" />)
    await screen.findByTestId('graph')
    const es = FakeES.all[0]!
    expect(es.url).toBe('/api/steps/st1/events')
    act(() => es.emit('tool_done', { seq: 2, node: tool }))
    expect(await screen.findByText('read_file')).toBeTruthy()
    act(() => es.emit('waypoint', { seq: 4, node: wp }))
    expect(await screen.findByText('Live answer')).toBeTruthy()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    await act(async () => {})
    const items = screen.getAllByRole('listitem').map((l) => l.textContent)
    expect(items.filter((t) => t === 'Live answer')).toHaveLength(1)
    expect(items.filter((t) => t === 'read_file')).toHaveLength(1)
    expect(FakeES.all).toHaveLength(1)
  })
})
