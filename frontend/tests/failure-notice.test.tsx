import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'
import { FailureNotices, failureNotices, type StepOut } from '../src/panel/failure-notice'
import { toElements, type GraphNode } from '../src/graph/to-elements'

const graphProps = vi.hoisted(() => [] as { onSelect?: (id: string) => void }[])
vi.mock('../src/graph/graph-view', () => ({
  GraphView: (p: { onSelect?: (id: string) => void }) => {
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

const res = (status: number, body?: unknown): Response =>
  new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

const at = '2026-01-01T10:15:00Z'
const n = (id: string, kind: GraphNode['kind'], parent: string | null, extra = {}): GraphNode =>
  ({
    id,
    kind,
    parent_id: parent,
    step_id: null,
    session_id: 's1',
    model: 'm',
    created_at: at,
    ...extra,
  }) as GraphNode

// Shaped like loop.py `_parent_id()`: each node chains to the step's previous node.
const root = n('r', 'root', null)
const w1 = n('w1', 'waypoint', 'r', {
  step_id: 'st0',
  waypoint: {
    title: 'Overview',
    summary: 'S',
    key_points: [],
    confidence: 'high',
    refs: [],
    assumptions: [],
    open_questions: [],
    next_moves: [],
  },
})
const t1 = n('t1', 'tool', 'w1', {
  step_id: 'st1',
  tool: { name: 'read_file', args: { path: 'README.md' }, output: 'Overview' },
})
const e1 = n('e1', 'error', 't1', { step_id: 'st1', error: 'invalid answer' })
// A legacy step steered from the error node e1.
const e2 = n('e2', 'error', 'e1', { step_id: 'st2', error: 'second' })
const nodes = [root, w1, t1, e1, e2]

const step = (id: string, extra: Partial<StepOut> = {}): StepOut => ({
  id,
  status: 'error',
  parent_node_id: 'w1',
  wedge: 'deeper',
  error: 'invalid answer',
  dismissed: false,
  ...extra,
})

describe('failureNotices', () => {
  it('anchors at the nearest drawn ancestor, root for Intake, and hides superseded/dismissed', () => {
    const steps = [
      step('st0', { status: 'done', error: null }),
      step('st1'),
      step('st2', { parent_node_id: 'e1', error: 'second' }),
      step('si', { parent_node_id: null, wedge: 'intake', status: 'interrupted' }),
      step('si2', { parent_node_id: null, wedge: 'intake', status: 'done' }),
      step('so', { parent_node_id: null, wedge: 'overview', error: 'overview failed' }),
      step('sd', { dismissed: true }),
    ]
    const f = failureNotices(steps, nodes)
    expect(f.map((x) => [x.step.id, x.anchor])).toEqual([
      ['st1', 'w1'],
      ['st2', 'w1'],
      ['so', 'r'],
    ])
    expect(f[0]!.noRetry).toBeNull()
    expect(f[1]!.noRetry).toMatch(/waypoint/)
    expect(f[2]!.noRetry).toMatch(/kind of step/)
  })

  it('agrees with the canvas "N failed" count on the same fixture', () => {
    const steps = [
      step('st1'),
      step('st2', { parent_node_id: 'e1', error: 'second' }),
      step('si', { parent_node_id: null, wedge: 'intake', status: 'interrupted' }),
      step('sd', { dismissed: true }),
    ]
    const counted = new Map<string, number>()
    for (const f of failureNotices(steps, nodes)) {
      counted.set(f.anchor, (counted.get(f.anchor) ?? 0) + 1)
    }
    const labelled = new Map<string, number>()
    for (const el of toElements(nodes, { steps })) {
      const c = (el.data as { failedCount?: number }).failedCount
      if (c) labelled.set(el.data.id!, c)
    }
    expect(labelled).toEqual(counted)
    expect(counted).toEqual(
      new Map([
        ['w1', 2],
        ['r', 1],
      ]),
    )
  })
})

describe('FailureNotices', () => {
  const fetchMock = vi.fn<typeof fetch>()
  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })
  const show = (steps: StepOut[], owner: boolean) => {
    const cb = { onRetried: vi.fn(), onDismissed: vi.fn(), onRefetch: vi.fn() }
    render(
      <FailureNotices
        sessionId="s1"
        failures={failureNotices(steps, nodes)}
        owner={owner}
        {...cb}
      />,
    )
    return cb
  }

  it('owner sees Retry and Dismiss; a viewer sees the notice only', () => {
    show([step('st1')], true)
    expect(screen.getByText('Step failed')).toBeTruthy()
    expect(screen.getByText('invalid answer')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Dismiss' })).toBeTruthy()
    cleanup()
    show([step('st1')], false)
    expect(screen.getByText('invalid answer')).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it.each(['intake', 'overview', 'quiz_answer'])('no Retry for %s, with a reason', (wedge) => {
    show([step('x', { wedge, parent_node_id: wedge === 'quiz_answer' ? 'w1' : null })], true)
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    expect(screen.getByText(/Retry isn't available/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Dismiss' })).toBeTruthy()
  })

  it('a legacy error-node parent: no Retry, Dismiss posts with the CSRF header', async () => {
    fetchMock.mockResolvedValue(res(204))
    const cb = show([step('st2', { parent_node_id: 'e1' })], true)
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    await vi.waitFor(() => expect(cb.onDismissed).toHaveBeenCalledWith('st2'))
    const [url, init] = fetchMock.mock.calls[0]!
    expect(String(url)).toBe('/api/sessions/s1/steps/st2/dismiss')
    expect(init?.method).toBe('POST')
    expect(new Headers(init?.headers).get('X-Ahoy-CSRF')).toBe('1')
  })

  it('429 keeps the notice and shows the message', async () => {
    fetchMock.mockResolvedValue(
      res(429, { detail: { reason: 'quota_exceeded', message: 'No steps left today.' } }),
    )
    const cb = show([step('st1')], true)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect((await screen.findByRole('alert')).textContent).toBe('No steps left today.')
    expect(screen.getByText('invalid answer')).toBeTruthy()
    expect(cb.onRetried).not.toHaveBeenCalled()
  })

  it('409 already_handled refetches', async () => {
    fetchMock.mockResolvedValue(res(409, { detail: { reason: 'already_handled' } }))
    const cb = show([step('st1')], true)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await vi.waitFor(() => expect(cb.onRefetch).toHaveBeenCalled())
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('stacks two failures on one anchor oldest first', () => {
    show([step('st1', { error: 'first' }), step('st2', { error: 'later' })], true)
    const groups = screen.getAllByRole('group', { name: 'Step failed' })
    expect(groups.map((g) => g.textContent)).toEqual([
      expect.stringContaining('first'),
      expect.stringContaining('later'),
    ])
    expect(within(groups[0]!).getByText(/\d\d:\d\d/).className).toContain('num')
    expect(
      within(groups[0]!)
        .getByText(/\d\d:\d\d/)
        .getAttribute('datetime'),
    ).toBe(at)
  })
})

describe('session page wiring', () => {
  const fetchMock = vi.fn<typeof fetch>()
  let login = 'alice'
  let session: (call: number) => unknown
  let gets = 0
  const base = {
    id: 's1',
    repo_id: 7,
    repo_full_name: 'fixture/demo',
    ref: 'main',
    commit_sha: 'abcdef1234567890',
    created_at: at,
    owner: 'alice',
    private: true,
    shared: false,
    status: 'ready',
    status_reason: null,
  }
  beforeEach(() => {
    graphProps.length = 0
    FakeES.all = []
    gets = 0
    login = 'alice'
    fetchMock.mockReset()
    vi.stubGlobal('EventSource', FakeES)
    vi.stubGlobal('fetch', (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url)
      if (u === '/api/me') return Promise.resolve(res(200, { id: 'u', login, avatar_url: '' }))
      if (u === '/api/me/settings') {
        return Promise.resolve(
          res(200, {
            mode: 'safe',
            allowlist: [],
            model: 'mock',
            allowed_models: ['mock'],
            default_allowlist: [],
          }),
        )
      }
      if (u === '/api/sessions/s1')
        return Promise.resolve(
          res(200, { ...base, is_owner: login === 'alice', ...(session(gets++) as object) }),
        )
      return fetchMock(url, init)
    })
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })
  const notice = () => screen.queryByRole('group', { name: 'Step failed' })
  const found = () => screen.findByRole('group', { name: 'Step failed' })
  const open = async (nodeId: string): Promise<void> => {
    render(<App pathname="/s/s1" />)
    await screen.findByTestId('graph')
    await act(async () => {})
    act(() => graphProps.at(-1)!.onSelect!(nodeId))
  }

  it('dismiss hides the notice at once; a late stale poll does not bring it back', async () => {
    session = () => ({ nodes, steps: [step('st0', { status: 'done', error: null }), step('st1')] })
    fetchMock.mockResolvedValue(res(204))
    await open('w1')
    fireEvent.click(within(await found()).getByRole('button', { name: 'Dismiss' }))
    await vi.waitFor(() => expect(notice()).toBeNull())
    // The refetch after Dismiss (and any later poll) still says dismissed: false.
    await vi.waitFor(() => expect(gets).toBeGreaterThanOrEqual(2))
    await act(async () => {})
    expect(notice()).toBeNull()
  })

  it('a legacy failure shows on the nearest drawn ancestor and a call opened under it', async () => {
    session = () => ({ nodes, steps: [step('st2', { parent_node_id: 'e1', error: 'second' })] })
    await open('t1')
    const group = await found()
    expect(group.textContent).toContain('second')
    expect(within(group).queryByRole('button', { name: 'Retry' })).toBeNull()
    expect(within(group).getByRole('button', { name: 'Dismiss' })).toBeTruthy()
  })

  it('keeps a waypoint’s failure notice visible when opening its blocked call', async () => {
    const blocked = n('b1', 'blocked', 't1', {
      step_id: 'st1',
      blocked: { command: 'sqlite3 wiki.db .schema', reason: 'Outside the Safe allowlist' },
    })
    const recovery = n('t2', 'tool', blocked.id, {
      step_id: 'st1',
      tool: { name: 'read_file', args: { path: 'migrations/001.sql' }, output: 'schema' },
    })
    const w2 = n('w2', 'waypoint', recovery.id, {
      step_id: 'st1',
      waypoint: { ...w1.waypoint!, title: 'Follow-up' },
    })
    const failedCall = n('t3', 'tool', w2.id, { step_id: 'st2', tool: t1.tool })
    const failedEnd = n('e3', 'error', failedCall.id, { step_id: 'st2', error: 'invalid answer' })
    session = () => ({
      nodes: [root, w1, t1, blocked, recovery, w2, failedCall, failedEnd],
      steps: [
        step('st0', { status: 'done', error: null }),
        step('st1', { status: 'done', error: null }),
        step('st2', { parent_node_id: w2.id }),
      ],
    })
    await open(w2.id)
    const call = await screen.findByRole('button', { name: 'sqlite3 wiki.db .schema' })
    expect(notice()?.textContent).toContain('invalid answer')

    fireEvent.click(call)
    expect(screen.getByRole('heading', { name: 'Blocked command' })).toBeTruthy()
    expect(notice()?.textContent).toContain('invalid answer')
  })

  it('viewers see the notice without buttons', async () => {
    login = 'bob'
    session = () => ({ nodes, steps: [step('st1')] })
    await open('w1')
    const group = await found()
    expect(group.textContent).toContain('invalid answer')
    expect(within(group).queryByRole('button')).toBeNull()
  })

  it('Retry follows the new step and drops the notice', async () => {
    session = () => ({ nodes, steps: [step('st1')] })
    fetchMock.mockResolvedValue(res(201, { step_id: 'st9' }))
    await open('w1')
    fireEvent.click(within(await found()).getByRole('button', { name: 'Retry' }))
    await vi.waitFor(() => expect(FakeES.all.map((e) => e.url)).toContain('/api/steps/st9/events'))
    expect(String(fetchMock.mock.calls[0]![0])).toBe('/api/sessions/s1/steps/st1/retry')
    expect(notice()).toBeNull()
  })

  it('an SSE error refetches the session and the notice appears', async () => {
    session = (i) =>
      i === 0
        ? { nodes: [root, w1], steps: [step('st1', { status: 'running', error: null })] }
        : { nodes, steps: [step('st1')] }
    await open('w1')
    const es = FakeES.all[0]!
    act(() => es.emit('error', { seq: 3, node: e1 }))
    expect((await found()).textContent).toContain('invalid answer')
  })
})
