import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'
import type { Me } from '../src/app/avatar-menu'

const res = (body: unknown, status = 200): Response =>
  new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

const settings = {
  mode: 'safe',
  allowlist: ['ls'],
  model: 'mock',
  allowed_models: ['mock'],
  default_allowlist: ['ls'],
}
const lost = [{ id: 'x1', repo_full_name: 'acme/gone', created_at: '2026-03-04T10:00:00Z' }]
let lostReply: () => Response
let accountReply: () => Response
let github: Me['github']
const calls: { url: string; method: string; body: unknown }[] = []
const assign = vi.fn()

beforeEach(() => {
  calls.length = 0
  assign.mockReset()
  lostReply = () => res(lost)
  accountReply = () => res(null, 204)
  github = 'linked'
  vi.stubGlobal('location', { ...window.location, pathname: '/settings', assign })
  vi.stubGlobal('fetch', (url: RequestInfo | URL, init?: RequestInit) => {
    const u = String(url)
    const method = init?.method ?? 'GET'
    calls.push({ url: u, method, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    if (u === '/api/me' && method === 'GET')
      return Promise.resolve(res({ id: 'u', login: 'Alice', avatar_url: '', github }))
    if (u === '/api/me/settings') return Promise.resolve(res(settings))
    if (u === '/api/me/inaccessible-sessions') return Promise.resolve(lostReply())
    if (u === '/api/sessions/x1' && method === 'DELETE') return Promise.resolve(res(null, 204))
    if (u === '/api/me' && method === 'DELETE') return Promise.resolve(accountReply())
    return Promise.resolve(res([]))
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('settings danger zone', () => {
  it.each(['linked', 'reconnect', 'none'] as const)(
    'describes deletion with GitHub status %s',
    async (status) => {
      github = status
      render(<App pathname="/settings" />)
      const copy = await screen.findByText(/^Removes all your sessions/)
      expect(copy.textContent?.includes('GitHub tokens')).toBe(status !== 'none')
      expect(copy.textContent?.includes('revokes its access on GitHub')).toBe(status !== 'none')
    },
  )

  it('lists lost-access sessions and deletes one', async () => {
    render(<App pathname="/settings" />)
    expect(await screen.findByText('acme/gone')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Delete acme/gone session' }))
    await vi.waitFor(() => expect(screen.queryByText('acme/gone')).toBeNull())
    expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/sessions/x1')).toBe(true)
    expect(screen.getByText(/^None\./)).toBeTruthy()
  })

  it('shows the empty text, and Retry after a 503', async () => {
    lostReply = () => res({ detail: 'github' }, 503)
    render(<App pathname="/settings" />)
    const retry = await screen.findByRole('button', { name: 'Retry' })
    lostReply = () => res([])
    fireEvent.click(retry)
    expect(await screen.findByText(/^None\./)).toBeTruthy()
  })

  it('keeps Delete account disabled until the login is typed, then signs out on 204', async () => {
    render(<App pathname="/settings" />)
    const btn = await screen.findByRole('button', { name: 'Delete account' })
    expect((btn as HTMLButtonElement).disabled).toBe(true)
    const input = screen.getByLabelText('Type Alice to confirm')
    fireEvent.change(input, { target: { value: 'Ali' } })
    expect((btn as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(input, { target: { value: 'Alice' } })
    expect((btn as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(btn)
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith('/signin'))
    expect(calls.find((c) => c.method === 'DELETE' && c.url === '/api/me')?.body).toEqual({
      confirm_login: 'Alice',
    })
  })

  it('shows an inline error on a 400 and stays put', async () => {
    accountReply = () => res({ detail: { reason: 'confirm_login_mismatch' } }, 400)
    render(<App pathname="/settings" />)
    const btn = await screen.findByRole('button', { name: 'Delete account' })
    fireEvent.change(screen.getByLabelText('Type Alice to confirm'), { target: { value: 'Alice' } })
    fireEvent.click(btn)
    expect((await screen.findByRole('alert')).textContent).toMatch(/doesn't match/)
    expect(assign).not.toHaveBeenCalled()
  })
})
