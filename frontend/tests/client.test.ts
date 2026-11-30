import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api } from '../src/api/client'

const fetchMock = vi.fn<typeof fetch>()
const assign = vi.fn()

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

beforeEach(() => {
  fetchMock.mockReset()
  assign.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('location', { assign, pathname: '/' })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('api client', () => {
  it('sends the CSRF header and same-origin credentials', async () => {
    fetchMock.mockResolvedValue(json(200, { ok: true }))
    await api.get('/api/me')
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/me')
    expect(init?.credentials).toBe('same-origin')
    expect(new Headers(init?.headers).get('X-Ahoy-CSRF')).toBe('1')
    expect(init?.method).toBe('GET')
    expect(init?.body).toBeUndefined()
  })

  it('encodes a JSON body with a content type', async () => {
    fetchMock.mockResolvedValue(json(201, { id: 's1' }))
    await api.post('/api/sessions', { body: { repo_id: 42 } })
    const [, init] = fetchMock.mock.calls[0]!
    expect(init?.method).toBe('POST')
    expect(init?.body).toBe(JSON.stringify({ repo_id: 42 }))
    const headers = new Headers(init?.headers)
    expect(headers.get('Content-Type')).toBe('application/json')
    expect(headers.get('X-Ahoy-CSRF')).toBe('1')
  })

  it('types path, body and response from the generated schema', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(json(200, { id: 's1' })))
    // Type-only: never invoked, tsc must reject each call.
    const _rejected = async () => {
      // @ts-expect-error unknown path
      await api.get('/api/nope')
      // @ts-expect-error body is required and must match CreateSession
      await api.post('/api/sessions', { body: { wrong: true } })
      // @ts-expect-error path params are required
      await api.get('/api/sessions/{id}')
    }
    void _rejected
    await api.get('/api/sessions/{id}', { path: { id: 'a b' } })
    expect(fetchMock.mock.calls.at(-1)![0]).toBe('/api/sessions/a%20b')
  })

  it('returns parsed JSON', async () => {
    fetchMock.mockResolvedValue(json(200, { a: 1 }))
    await expect(api.get('/api/me')).resolves.toEqual({ a: 1 })
  })

  it('redirects to /signin on 401', async () => {
    fetchMock.mockResolvedValue(json(401, { detail: 'not signed in' }))
    await expect(api.get('/api/me')).rejects.toBeInstanceOf(ApiError)
    expect(assign).toHaveBeenCalledWith('/signin')
  })

  it('reason is a string detail as-is', async () => {
    fetchMock.mockResolvedValue(json(409, { detail: 'private_repo_notice_required' }))
    const err = (await api
      .post('/api/sessions', { body: { repo_id: 1 } })
      .catch((e: unknown) => e)) as ApiError
    expect(err.reason).toBe('private_repo_notice_required')
  })

  it('raises ApiError carrying detail.reason', async () => {
    fetchMock.mockResolvedValue(json(403, { detail: { reason: 'repo_access_revoked' } }))
    const err = await api.get('/api/me').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    const apiErr = err as ApiError
    expect(apiErr.status).toBe(403)
    expect(apiErr.detail).toEqual({ reason: 'repo_access_revoked' })
    expect(apiErr.reason).toBe('repo_access_revoked')
    expect(assign).not.toHaveBeenCalled()
  })

  it('keeps a string detail', async () => {
    fetchMock.mockResolvedValue(json(404, { detail: 'Not Found' }))
    const err = (await api.get('/api/me').catch((e: unknown) => e)) as ApiError
    expect(err.status).toBe(404)
    expect(err.detail).toBe('Not Found')
    expect(err.reason).toBe('Not Found')
  })

  it.each(['put', 'patch', 'delete'] as const)('sends the CSRF header on %s', async (m) => {
    fetchMock.mockImplementation(() => Promise.resolve(json(200, {})))
    // Methods without generated operations: exercise the verb directly.
    const call = api[m] as unknown as (p: string) => Promise<unknown>
    await call('/api/me')
    const [, init] = fetchMock.mock.calls[0]!
    expect(init?.method).toBe(m.toUpperCase())
    expect(new Headers(init?.headers).get('X-Ahoy-CSRF')).toBe('1')
    expect(init?.credentials).toBe('same-origin')
  })

  it.each(['', '.', '..'])('rejects path param %j', async (id) => {
    await expect(api.get('/api/sessions/{id}', { path: { id } })).rejects.toBeInstanceOf(TypeError)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('uses a non-JSON error body as detail', async () => {
    fetchMock.mockResolvedValue(new Response('upstream down', { status: 502 }))
    const err = (await api.get('/api/me').catch((e: unknown) => e)) as ApiError
    expect(err.status).toBe(502)
    expect(err.detail).toBe('upstream down')
  })

  it('uses statusText for an empty error body', async () => {
    fetchMock.mockResolvedValue(new Response('', { status: 500, statusText: 'Boom' }))
    const err = (await api.get('/api/me').catch((e: unknown) => e)) as ApiError
    expect(err.detail).toBe('Boom')
  })

  it('returns undefined on 204', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    await expect(api.get('/api/me')).resolves.toBeUndefined()
  })

  it.each([
    ['', 'empty'],
    ['<html>', 'non-JSON'],
  ])('ApiError on 2xx %j body', async (body) => {
    fetchMock.mockResolvedValue(new Response(body, { status: 200 }))
    const err = await api.get('/api/me').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(200)
  })

  it('encodes query params and arrays', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(json(200, [])))
    const get = api.get as unknown as (p: string, o: object) => Promise<unknown>
    await get('/api/repos', { query: { q: 'a b&c', tag: ['x', 'y'], skip: undefined } })
    expect(fetchMock.mock.calls[0]![0]).toBe('/api/repos?q=a+b%26c&tag=x&tag=y')
  })

  it('does not redirect when already on /signin', async () => {
    vi.stubGlobal('location', { assign, pathname: '/signin' })
    fetchMock.mockResolvedValue(json(401, { detail: 'no' }))
    await expect(api.get('/api/me')).rejects.toBeInstanceOf(ApiError)
    expect(assign).not.toHaveBeenCalled()
  })
})
