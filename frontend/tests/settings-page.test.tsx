import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const DEFAULTS = ['ls', 'cat', 'git log']
let stored: { mode: string; allowlist: string[]; model: string }
const puts: unknown[] = []

beforeEach(() => {
  stored = { mode: 'safe', allowlist: [...DEFAULTS], model: 'mock' }
  puts.length = 0
  vi.stubGlobal(
    'fetch',
    vi.fn((url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url)
      if (u === '/api/me')
        return Promise.resolve(
          json({ id: 'u', login: 'alice', avatar_url: '', github: 'linked', google: false }),
        )
      if (u === '/api/sessions' || u === '/api/me/inaccessible-sessions')
        return Promise.resolve(json([]))
      if (init?.method === 'PUT') {
        stored = JSON.parse(String(init.body))
        puts.push(stored)
      }
      return Promise.resolve(
        json({ ...stored, allowed_models: ['mock', 'other'], default_allowlist: DEFAULTS }),
      )
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

describe('connected accounts', () => {
  it('focuses Connect GitHub and starts the link with the CSRF header', async () => {
    const assign = vi.fn()
    vi.stubGlobal('location', { pathname: '/settings', search: '?connect=github', assign })
    const fetchMock = vi.fn((url: RequestInfo | URL) =>
      Promise.resolve(
        url === '/api/me'
          ? json({
              login: 'dave@example.test',
              avatar_url: null,
              github: 'none',
              google: true,
              google_email: 'dave@example.test',
            })
          : url === '/auth/github/link'
            ? json({ authorize_url: '/auth/mock/authorize?provider=github' })
            : json(null),
      ),
    )
    vi.stubGlobal('fetch', fetchMock)
    render(<App pathname="/settings" />)
    const button = await screen.findByRole('button', { name: 'Connect GitHub' })
    expect(document.activeElement).toBe(button)
    const accounts = screen.getByRole('region', { name: 'Connected accounts' })
    expect(within(accounts).getByText('Linked (dave@example.test)')).toBeTruthy()
    fireEvent.click(button)
    await waitFor(() => expect(assign).toHaveBeenCalledWith('/auth/mock/authorize?provider=github'))
    expect(fetchMock).toHaveBeenCalledWith(
      '/auth/github/link',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Ahoy-CSRF': '1' }),
      }),
    )
  })

  it.each([400, 404])('shows an expired request without confirm controls on %i', async (status) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(json({ detail: 'pending link not found' }, status)),
    )
    render(<App pathname="/settings/link" />)
    const notice = screen.getByRole('status')
    expect(notice.textContent).toBe('Loading…')
    expect(await screen.findByText('This link request has expired.')).toBe(notice)
    expect(screen.getAllByRole('status')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Confirm' })).toBeNull()
  })

  it('keeps Confirm and Cancel available after a failed confirm', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((url: RequestInfo | URL) =>
        Promise.resolve(
          url === '/auth/link/pending'
            ? json({ provider: 'google', display: 'alice@example.test' })
            : json({ detail: 'failed' }, 500),
        ),
      ),
    )
    render(<App pathname="/settings/link" />)
    const confirm = await screen.findByRole('button', { name: 'Confirm' })
    fireEvent.click(confirm)
    expect((await screen.findByRole('alert')).textContent).toBe("That didn't work. Try again.")
    expect(confirm).toHaveProperty('disabled', false)
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveProperty('disabled', false)
  })

  it('shows the linked Google email when the handle is a GitHub login', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((url: RequestInfo | URL) =>
        Promise.resolve(
          url === '/api/me'
            ? json({
                login: 'alice',
                avatar_url: null,
                github: 'linked',
                google: true,
                google_email: 'alice@example.test',
              })
            : json(null),
        ),
      ),
    )
    render(<App pathname="/settings" />)
    const accounts = await screen.findByRole('region', { name: 'Connected accounts' })
    expect(within(accounts).getByText('@alice')).toBeTruthy()
    expect(within(accounts).getByText('Linked (alice@example.test)')).toBeTruthy()
  })

  it('shows the Google email and displays the failure notice after a rejected confirm', async () => {
    window.history.replaceState(null, '', '/settings/link')
    const response = Object.defineProperties(new Response('<html></html>'), {
      redirected: { value: true },
      url: { value: new URL('/settings?link_error=account_in_use', window.location.href).href },
    })
    const fetchMock = vi.fn((url: RequestInfo | URL) =>
      Promise.resolve(
        url === '/auth/link/pending'
          ? json({ provider: 'google', display: 'alice@example.test' })
          : url === '/auth/link/confirm'
            ? response
            : json(null),
      ),
    )
    vi.stubGlobal('fetch', fetchMock)
    render(<App pathname="/settings/link" />)
    expect(
      await screen.findByRole('heading', {
        name: 'Link Google alice@example.test to this aHoy account?',
      }),
    ).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    expect((await screen.findByRole('alert')).textContent).toContain('already linked to another')
    expect(window.location.search).toBe('?link_error=account_in_use')
    expect(fetchMock).toHaveBeenCalledWith(
      '/auth/link/confirm',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Ahoy-CSRF': '1' }),
      }),
    )
  })
})

describe('settings page', () => {
  it('saves a mode change', async () => {
    render(<App pathname="/settings" />)
    const group = await screen.findByRole('radiogroup', { name: 'Command mode' })
    expect(within(group).getByRole('radio', { name: /Safe/ })).toHaveProperty('checked', true)
    fireEvent.click(within(group).getByRole('radio', { name: /Auto/ }))
    await vi.waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0]).toMatchObject({ mode: 'auto' })
  })

  it('removes an allowlist entry, adds a default back, resets, and picks a model', async () => {
    render(<App pathname="/settings" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Remove cat' }))
    await vi.waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0]).toMatchObject({ allowlist: ['ls', 'git log'] })
    const add = await screen.findByLabelText('Add back')
    expect((add as HTMLSelectElement).value).toBe('cat')
    fireEvent.click(screen.getByRole('button', { name: 'Add command' }))
    await vi.waitFor(() => expect(puts).toHaveLength(2))
    expect(puts[1]).toMatchObject({ allowlist: DEFAULTS }) // default order kept
    expect(screen.getByRole('button', { name: 'Reset to default' })).toHaveProperty(
      'disabled',
      true,
    )
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'other' } })
    await vi.waitFor(() => expect(puts).toHaveLength(3))
    expect(puts[2]).toMatchObject({ model: 'other' })
  })

  it('is reached from the avatar menu', async () => {
    render(<App pathname="/" />)
    fireEvent.click(await screen.findByRole('button', { name: 'alice' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Settings' }))
    expect(window.location.pathname).toBe('/settings')
    window.history.pushState(null, '', '/')
  })
})
