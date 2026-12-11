import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ModeSwitch, NO_COMMANDS_TIP, nextMode } from '../src/app/mode-switch'
import { App } from '../src/app/app'

vi.mock('../src/graph/graph-view', () => ({
  GraphView: () => <div data-testid="graph" className="graph-canvas" tabIndex={-1} />,
}))

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

describe('ModeSwitch', () => {
  afterEach(cleanup)

  it('is a radio group; arrows move and select; Auto carries its triangle', () => {
    const onChange = vi.fn()
    const { container } = render(<ModeSwitch mode="safe" onChange={onChange} />)
    const group = screen.getByRole('radiogroup', { name: 'Commands' })
    const safe = within(group).getByRole('radio', { name: 'Safe' })
    expect(safe.getAttribute('aria-checked')).toBe('true')
    expect(safe.tabIndex).toBe(0)
    expect(within(group).getByRole('radio', { name: 'Auto' }).querySelector('svg')).not.toBeNull()
    fireEvent.keyDown(safe, { key: 'ArrowRight' })
    expect(onChange).toHaveBeenLastCalledWith('auto')
    fireEvent.keyDown(safe, { key: 'ArrowLeft' })
    expect(onChange).toHaveBeenLastCalledWith('read_only')
    expect(container.querySelector('.is-auto')).toBeNull()
  })

  it('turns red (is-auto) in Auto and is disabled with a tooltip for document sessions', () => {
    const { container } = render(
      <ModeSwitch mode="auto" onChange={vi.fn()} disabledReason={NO_COMMANDS_TIP} />,
    )
    expect(container.querySelector('.seg.is-auto')).not.toBeNull()
    expect(container.querySelector('.modes')!.getAttribute('title')).toBe(
      'No commands in document sessions',
    )
    for (const r of screen.getAllByRole('radio'))
      expect((r as HTMLButtonElement).disabled).toBe(true)
  })

  it('cycles Read-only -> Safe -> Auto -> Read-only', () => {
    expect(nextMode('read_only')).toBe('safe')
    expect(nextMode('safe')).toBe('auto')
    expect(nextMode('auto')).toBe('read_only')
  })
})

describe('mode switch on the session page', () => {
  const puts: unknown[] = []
  let failPut = false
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
    status: 'ready',
    status_reason: null,
    nodes: [
      { id: 'r', kind: 'root', parent_id: null, created_at: '2026-01-01T00:00:00Z' },
      {
        id: 'w1',
        kind: 'waypoint',
        parent_id: 'r',
        created_at: '2026-01-01T00:00:01Z',
        waypoint: { title: 'Overview', next_moves: [] },
      },
    ],
    steps: [],
  }
  const settings = {
    mode: 'safe',
    allowlist: ['ls'],
    model: 'mock',
    allowed_models: ['mock'],
    default_allowlist: ['ls'],
  }

  beforeEach(() => {
    puts.length = 0
    failPut = false
    vi.stubGlobal(
      'fetch',
      vi.fn((url: RequestInfo | URL, init?: RequestInit) => {
        const u = String(url)
        if (u === '/api/me')
          return Promise.resolve(json({ id: 'u', login: 'alice', avatar_url: '' }))
        if (u === '/api/me/settings') {
          if (init?.method === 'PUT') {
            puts.push(JSON.parse(String(init.body)))
            return Promise.resolve(
              failPut
                ? json({ detail: 'x' }, 500)
                : json({ ...settings, ...(puts.at(-1) as object) }),
            )
          }
          return Promise.resolve(json(settings))
        }
        return Promise.resolve(json(base))
      }),
    )
    vi.stubGlobal(
      'EventSource',
      class {
        addEventListener(): void {}
        close(): void {}
      },
    )
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('shows repo @ sha, the Remote badge and the switch; a click PUTs optimistically', async () => {
    render(<App pathname="/s/s1" />)
    const auto = await screen.findByRole('radio', { name: 'Auto' })
    expect(screen.getByText('@ abcdef1')).toBeTruthy()
    expect(screen.getByText(/Remote:/).textContent).toContain('Gemini')
    fireEvent.click(auto)
    expect(auto.getAttribute('aria-checked')).toBe('true') // before the server answers
    await vi.waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0]).toMatchObject({ mode: 'auto' })
  })

  it('rolls back and says so when the PUT fails', async () => {
    failPut = true
    render(<App pathname="/s/s1" />)
    fireEvent.click(await screen.findByRole('radio', { name: 'Read-only' }))
    await screen.findByText(/Couldn't change the command mode/)
    expect(screen.getByRole('radio', { name: 'Safe' }).getAttribute('aria-checked')).toBe('true')
  })

  it('Shift+Tab cycles only from the body or the chart, never from other controls', async () => {
    render(<App pathname="/s/s1" />)
    await screen.findByRole('radio', { name: 'Safe' })
    const safe = screen.getByRole('radio', { name: 'Safe' })
    // inside a control: untouched
    fireEvent.keyDown(safe, { key: 'Tab', shiftKey: true })
    await act(async () => {})
    expect(puts).toHaveLength(0)
    // on the body
    const ev = new KeyboardEvent('keydown', {
      key: 'Tab',
      shiftKey: true,
      bubbles: true,
      cancelable: true,
    })
    document.body.dispatchEvent(ev)
    expect(ev.defaultPrevented).toBe(true)
    await vi.waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0]).toMatchObject({ mode: 'auto' })
    // on the chart canvas
    fireEvent.keyDown(screen.getByTestId('graph'), { key: 'Tab', shiftKey: true })
    await vi.waitFor(() => expect(puts).toHaveLength(2))
    expect(puts[1]).toMatchObject({ mode: 'read_only' })
  })

  it('Shift+Tab does nothing while the steering wheel is open', async () => {
    render(<App pathname="/s/s1" />)
    await screen.findByRole('radio', { name: 'Safe' })
    const list = screen.getByRole('list', { name: 'Graph nodes' })
    const button = await vi.waitFor(() => within(list).getByRole('button', { name: 'Overview' }))
    await act(async () => {})
    button.focus()
    fireEvent.keyDown(button, { key: ' ' })
    await screen.findByRole('menu', { name: /Steering wheel/ })
    const ev = new KeyboardEvent('keydown', {
      key: 'Tab',
      shiftKey: true,
      bubbles: true,
      cancelable: true,
    })
    document.body.dispatchEvent(ev)
    await act(async () => {})
    expect(puts).toHaveLength(0)
  })
})
