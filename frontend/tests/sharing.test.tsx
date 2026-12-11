import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'

vi.mock('../src/graph/graph-view', () => ({ GraphView: () => <div data-testid="graph" /> }))

const json = (body: unknown): Response =>
  new Response(JSON.stringify(body), {
    status: 200,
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
  status: 'ready',
  status_reason: null,
  nodes: [],
  steps: [],
}
const settings = {
  mode: 'safe',
  allowlist: ['ls'],
  model: 'mock',
  allowed_models: ['mock'],
  default_allowlist: ['ls'],
}
const calls: { url: string; method: string; body: unknown }[] = []

function setup(login: string): void {
  calls.length = 0
  vi.stubGlobal('fetch', (url: RequestInfo | URL, init?: RequestInit) => {
    const u = String(url)
    const method = init?.method ?? 'GET'
    calls.push({ url: u, method, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    if (u === '/api/me') return Promise.resolve(json({ id: 'u', login, avatar_url: '' }))
    if (u === '/api/me/settings') return Promise.resolve(json(settings))
    if (u === '/api/sessions/s1/sharing') return Promise.resolve(json({ ...base, shared: true }))
    return Promise.resolve(json({ ...base, is_owner: login === 'alice' }))
  })
}

beforeEach(() => {
  vi.stubGlobal('EventSource', class {})
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }))
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('share control and viewer mode', () => {
  it('lets the owner toggle sharing, which PUTs and then shows the URL and Copy', async () => {
    setup('alice')
    render(<App pathname="/s/s1" />)
    const sw = await screen.findByRole('switch', { name: 'Shared' })
    expect(sw.getAttribute('aria-checked')).toBe('false')
    expect(screen.queryByText('View only')).toBeNull()
    fireEvent.click(sw)
    await vi.waitFor(() => expect(sw.getAttribute('aria-checked')).toBe('true'))
    const put = calls.find((c) => c.method === 'PUT')
    expect(put).toMatchObject({ url: '/api/sessions/s1/sharing', body: { shared: true } })
    expect(screen.getByLabelText('Session URL').textContent).toMatch(/\/s\/s1$/)
    expect(screen.getByRole('button', { name: 'Copy' })).toBeTruthy()
  })

  it('drops a poll that started before the sharing PUT and lands after it', async () => {
    setup('alice')
    let releaseOld: (r: Response) => void = () => undefined
    let n = 0
    const inner = fetch
    vi.stubGlobal('fetch', (url: RequestInfo | URL, init?: RequestInit) => {
      if (String(url) === '/api/sessions/s1' && ++n === 2) {
        return new Promise<Response>((resolve) => (releaseOld = resolve)) // the stale poll
      }
      return inner(url, init)
    })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      render(<App pathname="/s/s1" />)
      const sw = await screen.findByRole('switch', { name: 'Shared' })
      await act(async () => {
        vi.advanceTimersByTime(3000) // the ready poll: request 2, held
      })
      fireEvent.click(sw)
      await vi.waitFor(() => expect(sw.getAttribute('aria-checked')).toBe('true'))
      await act(async () => {
        releaseOld(json(base)) // old `shared: false`
      })
      expect(sw.getAttribute('aria-checked')).toBe('true')
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows a viewer the view-only bar and no owner controls', async () => {
    setup('bob')
    render(<App pathname="/s/s1" />)
    expect(await screen.findByText('View only')).toBeTruthy()
    expect(screen.getByText('Shared by alice')).toBeTruthy()
    expect(screen.queryByRole('switch')).toBeNull()
    expect(screen.queryByRole('radiogroup', { name: /Commands/ })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Copy' })).toBeNull()
    expect(calls.some((c) => c.url === '/api/me/settings')).toBe(false)
  })

  describe('losing access after load', () => {
    function pollWith(status: number): { sessionCalls: () => number } {
      let n = 0
      vi.stubGlobal('fetch', (url: RequestInfo | URL) => {
        const u = String(url)
        if (u === '/api/me') return Promise.resolve(json({ id: 'u', login: 'bob', avatar_url: '' }))
        if (u === '/api/sessions/s1') {
          n += 1
          return Promise.resolve(
            n === 1
              ? json({ ...base, is_owner: false })
              : new Response(JSON.stringify({ detail: 'x' }), {
                  status,
                  headers: { 'Content-Type': 'application/json' },
                }),
          )
        }
        return Promise.resolve(json({}))
      })
      return { sessionCalls: () => n }
    }

    it('a 404 poll replaces the page with "Session not found." and stops polling', async () => {
      const { sessionCalls } = pollWith(404)
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
      try {
        render(<App pathname="/s/s1" />)
        await screen.findByText('View only')
        await act(async () => {
          vi.advanceTimersByTime(3000)
        })
        expect(await screen.findByText('Session not found.')).toBeTruthy()
        expect(screen.queryByText('View only')).toBeNull()
        const calls = sessionCalls()
        await act(async () => {
          vi.advanceTimersByTime(10_000)
        })
        expect(sessionCalls()).toBe(calls)
      } finally {
        vi.useRealTimers()
      }
    })

    it('a 503 poll keeps the page', async () => {
      pollWith(503)
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
      try {
        render(<App pathname="/s/s1" />)
        await screen.findByText('View only')
        await act(async () => {
          vi.advanceTimersByTime(3000)
        })
        expect(screen.getByText('View only')).toBeTruthy()
        expect(screen.queryByText('Session not found.')).toBeNull()
      } finally {
        vi.useRealTimers()
      }
    })
  })
})
