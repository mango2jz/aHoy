import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'

// Every GraphView render's props, so a test can tell whether a poll re-rendered the graph.
const graphProps = vi.hoisted(() => [] as { nodes: unknown; onSelect?: (id: string) => void }[])
vi.mock('../src/graph/graph-view', () => ({
  GraphView: (p: { nodes: unknown; onSelect?: (id: string) => void }) => {
    graphProps.push(p)
    return <div data-testid="graph" />
  },
}))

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
  source_kind: 'github_repo',
  ref: 'main',
  commit_sha: 'abcdef1234567890',
  created_at: '2026-01-01T00:00:00Z',
  owner: 'alice',
  is_owner: true,
  private: true,
  shared: false,
  status_reason: null,
  nodes: [],
  steps: [],
}

// /api/me (fetched once per session page, for the owner check) is answered separately, so
// fetchMock sees, and its call counts count, only the session requests.
const meFetch = vi.fn(() => Promise.resolve(json({ id: 'u1', login: 'alice', avatar_url: '' })))

const settingsBody = {
  mode: 'safe',
  allowlist: ['ls', 'cat'],
  model: 'mock',
  allowed_models: ['mock'],
  default_allowlist: ['ls', 'cat'],
}
const settingsFetch = vi.fn(() => Promise.resolve(json(settingsBody)))

beforeEach(() => {
  settingsFetch.mockClear()
  graphProps.length = 0
  fetchMock.mockReset()
  meFetch.mockClear()
  FakeES.all = []
  vi.stubGlobal('EventSource', FakeES)
  vi.stubGlobal('fetch', (url: RequestInfo | URL, init?: RequestInit) =>
    String(url) === '/api/me'
      ? meFetch()
      : String(url) === '/api/me/settings'
        ? settingsFetch()
        : fetchMock(url, init),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  Reflect.deleteProperty(document, 'visibilityState')
})

const stubWidth = (narrow: boolean): void => {
  vi.stubGlobal(
    'matchMedia',
    (query: string) =>
      ({
        matches: narrow && query.includes('max-width: 1099px'),
        media: query,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
      }) as unknown as MediaQueryList,
  )
}

describe('session page', () => {
  describe('narrow window', () => {
    const node = { id: 'w1', kind: 'waypoint', parent_id: null, waypoint: { title: 'Mock answer' } }

    it('wide: no panel toggle, the panel is always shown', async () => {
      stubWidth(false)
      fetchMock.mockResolvedValue(json({ ...base, status: 'ready', nodes: [node] }))
      const { container } = render(<App pathname="/s/s1" />)
      await screen.findByTestId('graph')
      expect(screen.queryByRole('button', { name: /reading panel/ })).toBeNull()
      expect(container.querySelector('#reading-panel')!.getAttribute('data-open')).toBe('true')
    })

    it('narrow: the toggle hides and shows the sheet; selecting opens it; Esc closes it', async () => {
      stubWidth(true)
      fetchMock.mockResolvedValue(json({ ...base, status: 'ready', nodes: [node] }))
      const { container } = render(<App pathname="/s/s1" />)
      await screen.findByTestId('graph')
      const slot = container.querySelector<HTMLElement>('#reading-panel')!
      const toggle = screen.getByRole('button', { name: 'Hide reading panel' })
      expect(toggle.getAttribute('aria-expanded')).toBe('true')
      fireEvent.click(toggle)
      expect(toggle.getAttribute('aria-expanded')).toBe('false')
      expect(toggle.getAttribute('aria-label')).toBe('Show reading panel')
      expect(slot.getAttribute('data-open')).toBe('false')
      expect(slot.hasAttribute('inert')).toBe(true)
      act(() => graphProps.at(-1)!.onSelect!('w1'))
      expect(slot.getAttribute('data-open')).toBe('true')
      fireEvent.keyDown(slot, { key: 'Escape' })
      expect(slot.getAttribute('data-open')).toBe('false')
      expect(document.activeElement).toBe(toggle)
    })
  })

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
    const tool = {
      id: 't1',
      kind: 'tool',
      parent_id: 'r',
      tool: { name: 'read_file', args: { path: 'src/a.ts' }, output: 'file contents' },
    }
    const wp = {
      id: 'w1',
      kind: 'waypoint',
      parent_id: 't1',
      waypoint: {
        title: 'Live answer',
        summary: '',
        key_points: [],
        refs: [],
        assumptions: [],
        open_questions: [],
        next_moves: [],
      },
    }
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
    const nodeList = within(screen.getByRole('list', { name: 'Graph nodes' }))
    act(() => es.emit('tool_done', { seq: 2, node: tool }))
    await vi.waitFor(() => expect(graphProps.at(-1)?.nodes).toEqual([root, tool]))
    expect(nodeList.queryByRole('button', { name: 'read_file' })).toBeNull()
    act(() => es.emit('waypoint', { seq: 4, node: wp }))
    const answer = await nodeList.findByRole('button', { name: 'Live answer' })
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(graphProps.at(-1)?.nodes).toEqual([root, tool, wp])
    expect(nodeList.getAllByRole('button', { name: 'Live answer' })).toHaveLength(1)
    expect(nodeList.queryByRole('button', { name: 'read_file' })).toBeNull()
    fireEvent.click(answer)
    const calls = await screen.findAllByRole('button', { name: 'src/a.ts' })
    expect(calls).toHaveLength(1)
    fireEvent.click(calls[0]!)
    expect(screen.getByTestId('tool-output').textContent).toBe('file contents')
    expect(FakeES.all).toHaveLength(1)
  })

  describe('ETag polling', () => {
    const tagged = (body: unknown, etag: string): Response =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json', ETag: etag },
      })
    const notModified = (): Response => new Response(null, { status: 304 })
    const sent = (i: number): string | null =>
      new Headers(fetchMock.mock.calls[i]![1]?.headers).get('If-None-Match')

    // Hidden then visible: the ready poll re-fetches at once instead of after 3 s.
    let visibility: DocumentVisibilityState = 'visible'
    beforeEach(() => {
      visibility = 'visible'
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        get: () => visibility,
      })
    })
    const poll = async (): Promise<void> => {
      const before = fetchMock.mock.calls.length
      act(() => {
        visibility = 'hidden'
        document.dispatchEvent(new Event('visibilitychange'))
        visibility = 'visible'
        document.dispatchEvent(new Event('visibilitychange'))
      })
      await vi.waitFor(() => expect(fetchMock.mock.calls.length).toBe(before + 1))
      await act(async () => {})
    }
    const node = (title: string) => ({
      id: title,
      kind: 'waypoint',
      parent_id: null,
      waypoint: { title },
    })

    it('sends If-None-Match, keeps state on 304 and updates on a later 200', async () => {
      fetchMock
        .mockResolvedValueOnce(tagged({ ...base, status: 'ready', nodes: [node('One')] }, '"e1"'))
        .mockResolvedValueOnce(notModified())
        .mockResolvedValueOnce(
          tagged({ ...base, status: 'ready', nodes: [node('One'), node('Two')] }, '"e2"'),
        )
        .mockResolvedValueOnce(notModified())
      render(<App pathname="/s/s1" />)
      expect(await screen.findByText('One')).toBeTruthy()
      await act(async () => {})
      expect(sent(0)).toBeNull()
      expect(fetchMock.mock.calls[0]![1]?.cache).toBe('no-store')

      const renders = graphProps.length
      const nodes = graphProps.at(-1)!.nodes
      await poll()
      expect(sent(1)).toBe('"e1"')
      expect(graphProps.length).toBe(renders) // a 304 re-renders nothing
      expect(graphProps.at(-1)!.nodes).toBe(nodes)

      await poll()
      expect(sent(2)).toBe('"e1"')
      expect(await screen.findByText('Two')).toBeTruthy()
      expect(graphProps.at(-1)!.nodes).not.toBe(nodes)

      await poll()
      expect(sent(3)).toBe('"e2"')
      expect(screen.getByText('Two')).toBeTruthy()
    })

    it('keeps the ETag per session id', async () => {
      fetchMock.mockImplementation((url) => {
        const b = String(url).endsWith('/a')
        return Promise.resolve(
          tagged(
            {
              ...base,
              id: b ? 'a' : 'b',
              status: 'ready',
              nodes: [node(b ? 'A title' : 'B title')],
            },
            b ? '"ea"' : '"eb"',
          ),
        )
      })
      render(<App />)
      act(() => {
        window.history.pushState(null, '', '/s/a')
        window.dispatchEvent(new PopStateEvent('popstate'))
      })
      expect(await screen.findByText('A title')).toBeTruthy()
      await poll()
      act(() => {
        window.history.pushState(null, '', '/s/b')
        window.dispatchEvent(new PopStateEvent('popstate'))
      })
      expect(await screen.findByText('B title')).toBeTruthy()
      await act(async () => {})
      const detailCalls = (): (string | null)[][] =>
        fetchMock.mock.calls
          .filter(([u]) => String(u).startsWith('/api/sessions/'))
          .map(([u, i]) => [String(u), new Headers(i?.headers).get('If-None-Match')])
      expect(detailCalls()).toEqual([
        ['/api/sessions/a', null],
        ['/api/sessions/a', '"ea"'],
        ['/api/sessions/b', null], // never a's tag
      ])
      await poll()
      expect(detailCalls()[3]).toEqual(['/api/sessions/b', '"eb"'])
      window.history.replaceState(null, '', '/')
    })
  })
})
