import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSettings } from '../src/settings/use-settings'

const view = (mode: string) => ({
  mode,
  allowlist: ['ls'],
  model: 'mock',
  allowed_models: ['mock'],
  default_allowlist: ['ls'],
})

interface Pending {
  mode: string
  resolve: (r: Response) => void
}
let puts: Pending[]

const ok = (mode: string): Response =>
  new Response(JSON.stringify(view(mode)), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })

beforeEach(() => {
  puts = []
  vi.stubGlobal(
    'fetch',
    vi.fn((_url: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        const mode = (JSON.parse(String(init.body)) as { mode: string }).mode
        return new Promise<Response>((resolve) => puts.push({ mode, resolve }))
      }
      return Promise.resolve(ok('safe'))
    }),
  )
})
afterEach(() => vi.unstubAllGlobals())

async function loaded() {
  const h = renderHook(() => useSettings())
  await vi.waitFor(() => expect(h.result.current.settings).not.toBeNull())
  return h
}

describe('useSettings ordering', () => {
  it('an older PUT that resolves last never overwrites the newer choice', async () => {
    const h = await loaded()
    act(() => h.result.current.save({ mode: 'read_only' }))
    act(() => h.result.current.save({ mode: 'auto' }))
    expect(h.result.current.settings!.mode).toBe('auto')
    await act(async () => puts[1]!.resolve(ok('auto'))) // newer first
    await act(async () => puts[0]!.resolve(ok('read_only'))) // older last
    expect(h.result.current.settings!.mode).toBe('auto')
  })

  it('a failing newer save rolls back to the last confirmed value, not a stale older response', async () => {
    const h = await loaded()
    act(() => h.result.current.save({ mode: 'read_only' }))
    act(() => h.result.current.save({ mode: 'auto' }))
    await act(async () => puts[0]!.resolve(ok('read_only'))) // older confirms late
    await act(async () =>
      puts[1]!.resolve(
        new Response('{}', { status: 500, headers: { 'Content-Type': 'application/json' } }),
      ),
    )
    // The older response is superseded (ignored), so the rollback target is the loaded value.
    expect(h.result.current.settings!.mode).toBe('safe')
    expect(h.result.current.error).toBe(true)
  })
})
