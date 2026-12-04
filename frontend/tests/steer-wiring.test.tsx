import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SessionPage, READY_POLL_MS } from '../src/session/session-page'

// Every GraphView render's props: the element update in graph-view runs when `nodes` or
// `activeSteps` change identity, so stable references mean Cytoscape is not touched.
const graphProps = vi.hoisted(() => [] as { nodes: unknown; activeSteps: { nodeId: string }[] }[])
vi.mock('../src/graph/graph-view', () => ({
  GraphView: (p: { nodes: unknown; activeSteps: { nodeId: string }[] }) => {
    graphProps.push(p)
    return <div data-testid="graph" />
  },
}))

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

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const root = { id: 'r', kind: 'root', parent_id: null, created_at: '2026-01-01T00:00:00Z' }
const w1 = {
  id: 'w1',
  kind: 'waypoint',
  parent_id: 'r',
  created_at: '2026-01-01T00:00:01Z',
  waypoint: { title: 'Overview', next_moves: [] },
}
type Step = { id: string; status: string; parent_node_id: string | null }
const detail = (steps: Step[] = [], owner = 'alice') => ({
  id: 's1',
  repo_id: 7,
  repo_full_name: 'fixture/demo',
  ref: 'main',
  commit_sha: 'abcdef1234567890',
  created_at: '2026-01-01T00:00:00Z',
  owner,
  private: false,
  shared: false,
  status: 'ready',
  status_reason: null,
  nodes: [root, w1],
  steps,
})

let me = 'alice'
let current = detail()
let steer: (body: unknown) => Promise<Response>
const settingsBody = {
  mode: 'safe' as string,
  allowlist: ['ls'],
  model: 'mock',
  allowed_models: ['mock'],
  default_allowlist: ['ls'],
}
const calls: { method: string; url: string; body: unknown }[] = []

function fakeFetch(url: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const u = String(url)
  const method = init?.method ?? 'GET'
  const body: unknown = init?.body ? JSON.parse(String(init.body)) : undefined
  calls.push({ method, url: u, body })
  if (u === '/api/me') return Promise.resolve(json({ id: 'u', login: me, avatar_url: '' }))
  if (u === '/api/me/settings') return Promise.resolve(json(settingsBody))
  if (u === '/api/sessions/s1/steer') return steer(body)
  return Promise.resolve(json(current))
}
const posts = () => calls.filter((c) => c.method === 'POST')
const gets = () => calls.filter((c) => c.method === 'GET' && c.url === '/api/sessions/s1')

let n = 0
beforeEach(() => {
  me = 'alice'
  settingsBody.mode = 'safe'
  current = detail()
  calls.length = 0
  graphProps.length = 0
  n = 0
  steer = () => Promise.resolve(json({ step_id: `new${++n}` }, 201))
  FakeES.all = []
  vi.stubGlobal('EventSource', FakeES)
  vi.stubGlobal('fetch', vi.fn(fakeFetch))
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

async function overviewButton(): Promise<HTMLElement> {
  render(<SessionPage id="s1" />)
  await screen.findByTestId('graph')
  const list = screen.getByRole('list', { name: 'Graph nodes' })
  // wait for /api/me as well: the wheel needs the owner check
  await vi.waitFor(() => expect(calls.some((c) => c.url === '/api/me')).toBe(true))
  await act(async () => {})
  return within(list).getByRole('button', { name: 'Overview' })
}

function openWheel(button: HTMLElement): void {
  button.focus()
  fireEvent.keyDown(button, { key: ' ' })
}

function chooseActive(): void {
  // keyboard-opened wheel starts on Deeper (N); Enter chooses it
  fireEvent.keyDown(document.activeElement ?? window, { key: 'Enter' })
}

describe('steering from the session page', () => {
  it('Space on a waypoint opens the wheel; Esc closes it and restores focus', async () => {
    const btn = await overviewButton()
    openWheel(btn)
    expect(screen.getByRole('menu', { name: 'Steering wheel for Overview' })).toBeTruthy()
    fireEvent.keyDown(document.activeElement ?? window, { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(btn)
    expect(posts()).toHaveLength(0)
  })

  it('Enter on a waypoint selects it and opens no wheel', async () => {
    const btn = await overviewButton()
    btn.focus()
    // Enter is not intercepted (not default-prevented), so the browser turns it into a click
    expect(fireEvent.keyDown(btn, { key: 'Enter' })).toBe(true)
    expect(screen.queryByRole('menu')).toBeNull()
    fireEvent.click(btn)
    expect(btn.getAttribute('aria-current')).toBe('true')
    expect(screen.queryByRole('menu')).toBeNull()
    expect(posts()).toHaveLength(0)
  })

  it('choose sends exactly one POST with the parent and the wedge body', async () => {
    const btn = await overviewButton()
    openWheel(btn)
    chooseActive()
    expect(screen.queryByRole('menu')).toBeNull()
    await vi.waitFor(() => expect(posts()).toHaveLength(1))
    expect(posts()[0]!.body).toEqual({
      parent_id: 'w1',
      wedge: 'deeper',
      instruction: "Go one level more detailed on this node's topic.",
    })
    expect(document.activeElement).toBe(btn)
    // the new step is followed, and the steered node is announced as queued until it runs
    await vi.waitFor(() => expect(FakeES.all.map((e) => e.url)).toEqual(['/api/steps/new1/events']))
  })

  it('two quick chooses on one node make two POSTs (no client dedupe)', async () => {
    const pending: ((r: Response) => void)[] = []
    steer = () => new Promise((resolve) => pending.push(resolve))
    const btn = await overviewButton()
    openWheel(btn)
    chooseActive()
    openWheel(btn)
    chooseActive()
    await vi.waitFor(() => expect(posts()).toHaveLength(2))
    act(() => {
      pending[0]!(json({ step_id: 'a' }, 201))
      pending[1]!(json({ step_id: 'b' }, 201))
    })
    await vi.waitFor(() =>
      expect(FakeES.all.map((e) => e.url).sort()).toEqual([
        '/api/steps/a/events',
        '/api/steps/b/events',
      ]),
    )
  })

  it('a viewer gets no wheel, and the avatar shows the viewer, not the owner', async () => {
    me = 'bob'
    const btn = await overviewButton()
    const avatar = document.querySelector('.avatar-btn')!
    expect(avatar.textContent).toContain('bob')
    expect(avatar.textContent).not.toContain('alice')
    openWheel(btn)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(posts()).toHaveLength(0)
  })

  it('shows a steer error inline', async () => {
    steer = () => Promise.resolve(json({ detail: { reason: 'session_not_ready' } }, 409))
    const btn = await overviewButton()
    openWheel(btn)
    chooseActive()
    expect((await screen.findByRole('alert')).textContent).toBe(
      "Couldn't steer: the session isn't ready.",
    )
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('shows a 429 message, or a fallback sentence per reason', async () => {
    steer = () =>
      Promise.resolve(
        json({ detail: { reason: 'quota_exceeded', message: 'Daily limit reached (200).' } }, 429),
      )
    const btn = await overviewButton()
    openWheel(btn)
    chooseActive()
    expect((await screen.findByRole('alert')).textContent).toBe('Daily limit reached (200).')
    steer = () => Promise.resolve(json({ detail: { reason: 'running_limit' } }, 429))
    openWheel(btn)
    chooseActive()
    await vi.waitFor(() =>
      expect(screen.getByRole('alert').textContent).toBe(
        'Too many steps are running. Wait for one to finish.',
      ),
    )
  })

  it('follows every open step once, even when the poll and the steer response race', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    current = detail([
      { id: 'x', status: 'running', parent_node_id: 'w1' },
      { id: 'y', status: 'queued', parent_node_id: 'w1' },
    ])
    const btn = await overviewButton()
    await vi.waitFor(() => expect(FakeES.all).toHaveLength(2))
    expect(FakeES.all.map((e) => e.url).sort()).toEqual([
      '/api/steps/x/events',
      '/api/steps/y/events',
    ])
    // the poll lists a new step z before the steer response for it arrives
    let release: (r: Response) => void = () => {}
    steer = () => new Promise((resolve) => (release = resolve))
    openWheel(btn)
    chooseActive()
    current = detail([...current.steps, { id: 'z', status: 'queued', parent_node_id: 'w1' }])
    await act(async () => {
      vi.advanceTimersByTime(READY_POLL_MS)
    })
    await vi.waitFor(() => expect(FakeES.all).toHaveLength(3))
    await act(async () => release(json({ step_id: 'z' }, 201)))
    await act(async () => {
      vi.advanceTimersByTime(READY_POLL_MS)
    })
    await act(async () => {})
    expect(FakeES.all.map((e) => e.url).filter((u) => u.includes('/z/'))).toHaveLength(1)
    expect(FakeES.all).toHaveLength(3)

    // x finishes: its stream closes and, though a stale poll still lists it running, it is never reopened
    const x = FakeES.all.find((e) => e.url.includes('/x/'))!
    act(() =>
      x.emit('waypoint', {
        seq: 4,
        node: { ...w1, id: 'wx', parent_id: 'w1', created_at: '2026-01-01T00:00:02Z' },
      }),
    )
    expect(x.closed).toBe(true)
    await act(async () => {
      vi.advanceTimersByTime(READY_POLL_MS)
    })
    await act(async () => {})
    expect(FakeES.all.filter((e) => e.url.includes('/x/'))).toHaveLength(1)
  })

  it('the poll picks up a step created elsewhere, pauses when hidden and stops on unmount', async () => {
    // Deterministic: every timer is fake, and pending fetches are flushed explicitly.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    const flush = () =>
      act(async () => {
        for (let i = 0; i < 20; i++) await Promise.resolve()
      })
    const tick = async (ms: number) => {
      act(() => void vi.advanceTimersByTime(ms))
      await flush()
    }
    let visibility: DocumentVisibilityState = 'visible'
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility)
    const { unmount } = render(<SessionPage id="s1" />)
    await flush()
    expect(screen.getByTestId('graph')).toBeTruthy()
    expect(gets()).toHaveLength(1)

    current = detail([{ id: 'elsewhere', status: 'running', parent_node_id: 'w1' }])
    await tick(READY_POLL_MS - 1)
    expect(gets()).toHaveLength(1)
    await tick(1)
    expect(gets()).toHaveLength(2)
    expect(FakeES.all.map((e) => e.url)).toEqual(['/api/steps/elsewhere/events'])

    visibility = 'hidden'
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    await tick(READY_POLL_MS * 3)
    expect(gets()).toHaveLength(2)

    // back to visible: one fetch at once, then the interval resumes
    visibility = 'visible'
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(gets()).toHaveLength(3)
    await flush()
    await tick(READY_POLL_MS)
    expect(gets()).toHaveLength(4)

    unmount()
    await tick(READY_POLL_MS * 3)
    expect(gets()).toHaveLength(4)
    expect(FakeES.all.every((e) => e.closed)).toBe(true)
  })

  it('identical polls keep the graph props, so Cytoscape is not touched', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    current = detail([{ id: 'x', status: 'running', parent_node_id: 'w1' }])
    await overviewButton()
    await vi.waitFor(() => expect(FakeES.all).toHaveLength(1))
    await act(async () => {})
    const last = graphProps[graphProps.length - 1]!
    expect(last.activeSteps.map((a) => a.nodeId)).toEqual(['w1'])
    const renders = graphProps.length
    for (let i = 0; i < 2; i++) {
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS)
      })
      await act(async () => {})
    }
    expect(gets()).toHaveLength(3)
    const after = graphProps.slice(renders)
    for (const p of after) {
      expect(p.nodes).toBe(last.nodes)
      expect(p.activeSteps).toBe(last.activeSteps)
    }
  })

  it('a step the poll lists as finished stops pulsing and its stream closes', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    current = detail([{ id: 'x', status: 'running', parent_node_id: 'w1' }])
    await overviewButton()
    await vi.waitFor(() => expect(FakeES.all).toHaveLength(1))
    const x = FakeES.all[0]!
    // the live stream said running, then went quiet for good (no final event)
    act(() => x.emit('status', { seq: 0, status: 'running' }))
    act(() => x.emit('tool_started', { seq: 1, name: 'read_file' }))
    await act(async () => {})
    expect(screen.getByTestId('step-status').textContent).toBe('Step running')
    expect(screen.getByText('Running read_file')).toBeTruthy()
    expect(graphProps[graphProps.length - 1]!.activeSteps).toHaveLength(1)
    current = detail([{ id: 'x', status: 'done', parent_node_id: 'w1' }])
    await act(async () => {
      vi.advanceTimersByTime(READY_POLL_MS)
    })
    await act(async () => {})
    expect(graphProps[graphProps.length - 1]!.activeSteps).toEqual([])
    expect(x.closed).toBe(true)
    // the announcement follows the server's finished status, not the stale live one
    expect(screen.getByTestId('step-status').textContent).toBe('Step done')
    expect(screen.queryByText('Running read_file')).toBeNull()
    expect(FakeES.all).toHaveLength(1)
  })

  it('a held Space (key repeat) never picks a wedge', async () => {
    const btn = await overviewButton()
    openWheel(btn)
    fireEvent.keyDown(document.activeElement ?? window, { key: ' ', repeat: true })
    fireEvent.keyDown(document.activeElement ?? window, { key: 'Enter', repeat: true })
    expect(screen.getByRole('menu')).toBeTruthy()
    expect(posts()).toHaveLength(0)
    chooseActive()
    await vi.waitFor(() => expect(posts()).toHaveLength(1))
  })
})

describe('Allow blocked… on the session page', () => {
  const blk = (id: string, step: string, command: string) => ({
    id,
    kind: 'blocked',
    parent_id: 'w1',
    created_at: '2026-01-01T00:00:01Z',
    step_id: step,
    blocked: { command, reason: 'not on the allowlist' },
  })
  const setNodes = (extra: object[], wStep: string | null = 'st1') => {
    current = {
      ...detail(),
      nodes: [root, { ...w1, step_id: wStep }, ...extra],
    } as unknown as typeof current
  }
  const allowItem = () => screen.queryByRole('menuitem', { name: 'Allow blocked…' })
  const open = async () => {
    const btn = await overviewButton()
    openWheel(btn)
  }

  it('one blocked command: visible to the owner in Safe, and picking it posts the exact string', async () => {
    const cmd = 'ls; rm -rf x '
    setNodes([blk('b1', 'st1', cmd)])
    await open()
    fireEvent.click(allowItem()!)
    await vi.waitFor(() => expect(posts()).toHaveLength(1))
    expect(posts()[0]!.body).toEqual({
      parent_id: 'w1',
      wedge: 'allow_blocked',
      instruction: 'Run the command the captain just allowed.',
      allow_command: cmd,
    })
  })

  it('several commands: a chooser, duplicates collapsed, the chosen one is posted', async () => {
    setNodes([blk('b1', 'st1', 'rm a'), blk('b2', 'st1', 'curl b'), blk('b3', 'st1', 'rm a')])
    await open()
    fireEvent.click(allowItem()!)
    expect(posts()).toHaveLength(0)
    expect(screen.getAllByText('rm a')).toHaveLength(1)
    fireEvent.click(screen.getByText('curl b'))
    await vi.waitFor(() => expect(posts()).toHaveLength(1))
    expect((posts()[0]!.body as { allow_command: string }).allow_command).toBe('curl b')
  })

  it('identical commands collapse to one, which sends at once', async () => {
    setNodes([blk('b1', 'st1', 'rm a'), blk('b2', 'st1', 'rm a')])
    await open()
    fireEvent.click(allowItem()!)
    await vi.waitFor(() => expect(posts()).toHaveLength(1))
  })

  it('leaves out commands over 2000 characters, which the API would refuse', async () => {
    setNodes([blk('b1', 'st1', 'x'.repeat(2001))])
    await open()
    expect(screen.getByRole('menu')).toBeTruthy()
    expect(allowItem()).toBeNull()
    cleanup()
    setNodes([blk('b1', 'st1', 'x'.repeat(2000)), blk('b2', 'st1', 'y'.repeat(2001))])
    await open()
    fireEvent.click(allowItem()!)
    await vi.waitFor(() => expect(posts()).toHaveLength(1))
    expect((posts()[0]!.body as { allow_command: string }).allow_command).toHaveLength(2000)
  })

  it('is hidden with no blocked nodes', async () => {
    setNodes([])
    await open()
    expect(screen.getByRole('menu')).toBeTruthy()
    expect(allowItem()).toBeNull()
  })

  it('is hidden when the blocked nodes belong to a different step', async () => {
    setNodes([blk('b1', 'other', 'rm a')])
    await open()
    expect(screen.getByRole('menu')).toBeTruthy()
    expect(allowItem()).toBeNull()
  })

  it.each(['read_only', 'auto'])('is hidden in %s mode', async (mode) => {
    settingsBody.mode = mode
    setNodes([blk('b1', 'st1', 'rm a')])
    await open()
    expect(screen.getByRole('menu')).toBeTruthy()
    expect(allowItem()).toBeNull()
  })

  it('a viewer gets no wheel at all', async () => {
    me = 'bob'
    setNodes([blk('b1', 'st1', 'rm a')])
    await open()
    expect(screen.queryByRole('menu')).toBeNull()
    expect(posts()).toHaveLength(0)
  })
})
