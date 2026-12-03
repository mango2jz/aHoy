import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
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
      if (u === '/api/me') return Promise.resolve(json({ id: 'u', login: 'alice', avatar_url: '' }))
      if (u === '/api/sessions') return Promise.resolve(json([]))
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
})

describe('settings page', () => {
  it('saves a mode change, and leaves out the T29 sections', async () => {
    render(<App pathname="/settings" />)
    const group = await screen.findByRole('radiogroup', { name: 'Command mode' })
    expect(within(group).getByRole('radio', { name: /Safe/ })).toHaveProperty('checked', true)
    fireEvent.click(within(group).getByRole('radio', { name: /Auto/ }))
    await vi.waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0]).toMatchObject({ mode: 'auto' })
    expect(screen.queryByText('Delete my account')).toBeNull()
    expect(screen.queryByText('Sessions I can no longer open')).toBeNull()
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
