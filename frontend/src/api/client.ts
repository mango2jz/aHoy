import type { paths } from './schema'

export type Method = 'get' | 'post' | 'put' | 'patch' | 'delete'

type Op<P extends keyof paths, M extends Method> = NonNullable<paths[P][M]>

/** Paths that define an operation for method M. */
export type PathsFor<M extends Method> = {
  [P in keyof paths]: NonNullable<paths[P][M]> extends never ? never : P
}[keyof paths]

type JsonOf<T> = T extends { content: { 'application/json': infer B } } ? B : never

export type RequestBody<P extends keyof paths, M extends Method> =
  Op<P, M> extends { requestBody?: infer R } ? JsonOf<NonNullable<R>> : never

export type ResponseBody<P extends keyof paths, M extends Method> =
  Op<P, M> extends { responses: infer R }
    ? R extends { 200: infer T }
      ? JsonOf<T>
      : R extends { 201: infer T }
        ? JsonOf<T>
        : void
    : void

type PathParams<P extends keyof paths, M extends Method> =
  Op<P, M> extends { parameters: { path: infer T } } ? T : never
type QueryParams<P extends keyof paths, M extends Method> =
  Op<P, M> extends { parameters: { query?: infer T } } ? NonNullable<T> : never

export type RequestOptions<P extends keyof paths, M extends Method> = ([PathParams<P, M>] extends [
  never,
]
  ? { path?: undefined }
  : { path: PathParams<P, M> }) &
  ([QueryParams<P, M>] extends [never] ? { query?: undefined } : { query?: QueryParams<P, M> }) &
  ([RequestBody<P, M>] extends [never] ? { body?: undefined } : { body?: RequestBody<P, M> })

/** FastAPI `detail`: a string, a validation error list, or an object such as `{ reason: ... }`. */
export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, detail: unknown) {
    super(`API error ${status}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }

  /** `detail.message` of a 429 limit error, when the server sent one. */
  get message429(): string | undefined {
    if (this.status !== 429) return undefined
    const d = this.detail
    if (typeof d === 'object' && d !== null && 'message' in d) {
      const m = (d as { message: unknown }).message
      return typeof m === 'string' && m !== '' ? m : undefined
    }
    return undefined
  }

  /** A string `detail` (e.g. 409 `private_repo_notice_required`), else `detail.reason` when it is a string. */
  get reason(): string | undefined {
    const d = this.detail
    if (typeof d === 'string') return d
    if (typeof d === 'object' && d !== null && 'reason' in d) {
      const r = (d as { reason: unknown }).reason
      return typeof r === 'string' ? r : undefined
    }
    return undefined
  }
}

const LIMIT_FALLBACK: Record<string, string> = {
  quota_exceeded: "You've used today's step allowance. Try again tomorrow.",
  running_limit: 'Too many steps are running. Wait for one to finish.',
  session_limit: "You've reached the session limit. Delete one to open another.",
}

/** A 429's `message`, else a short sentence for its reason; undefined for any other error. */
export function limitMessage(e: unknown): string | undefined {
  if (!(e instanceof ApiError) || e.status !== 429) return undefined
  return e.message429 ?? LIMIT_FALLBACK[e.reason ?? ''] ?? 'Too many requests. Try again shortly.'
}

export const SIGNIN_PATH = '/signin'

function buildUrl(
  template: string,
  path: Record<string, unknown> | undefined,
  query: Record<string, unknown> | undefined,
): string {
  let url = template.replace(/\{([^}]+)\}/g, (_, key: string) => {
    const value = path?.[key]
    if (value === undefined || value === null) throw new Error(`missing path param ${key}`)
    const text = String(value)
    if (text === '' || text === '.' || text === '..') {
      throw new TypeError(`invalid path param ${key}: ${JSON.stringify(text)}`)
    }
    return encodeURIComponent(text)
  })
  if (query) {
    const qs = new URLSearchParams()
    for (const [k, v] of Object.entries(query)) {
      if (Array.isArray(v)) for (const item of v as unknown[]) qs.append(k, String(item))
      else if (v !== undefined && v !== null) qs.append(k, String(v))
    }
    const s = qs.toString()
    if (s) url += `?${s}`
  }
  return url
}

async function readDetail(res: Response): Promise<unknown> {
  const text = await res.text()
  if (!text) return res.statusText
  try {
    const parsed: unknown = JSON.parse(text)
    if (typeof parsed === 'object' && parsed !== null && 'detail' in parsed) {
      return (parsed as { detail: unknown }).detail
    }
    return parsed
  } catch {
    return text
  }
}

type RawOptions = {
  path?: Record<string, unknown> | undefined
  query?: Record<string, unknown> | undefined
  body?: unknown
}

/** Sends the request; a 401 sends the browser to sign-in. Errors other than 401 are left to the caller. */
async function send(
  method: Method,
  path: string,
  options: RawOptions,
  extra: { headers?: Record<string, string>; cache?: RequestCache } = {},
): Promise<Response> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    'X-Ahoy-CSRF': '1',
    ...extra.headers,
  }
  const init: RequestInit = {
    method: method.toUpperCase(),
    credentials: 'same-origin',
    headers,
  }
  if (extra.cache) init.cache = extra.cache
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(options.body)
  }
  const res = await fetch(buildUrl(path, options.path, options.query), init)
  if (res.status === 401) {
    if (window.location.pathname !== SIGNIN_PATH) window.location.assign(SIGNIN_PATH)
    throw new ApiError(401, await readDetail(res))
  }
  return res
}

async function readJson<T>(res: Response): Promise<T> {
  const text = await res.text()
  try {
    return JSON.parse(text) as T
  } catch {
    throw new ApiError(
      res.status,
      `expected JSON response, got ${text === '' ? 'empty body' : 'non-JSON body'}`,
    )
  }
}

async function request<P extends keyof paths, M extends Method>(
  method: M,
  path: P,
  options: RawOptions = {},
): Promise<ResponseBody<P, M>> {
  const res = await send(method, path, options)
  if (!res.ok) throw new ApiError(res.status, await readDetail(res))
  if (res.status === 204) return undefined as ResponseBody<P, M>
  return readJson<ResponseBody<P, M>>(res)
}

export type Conditional<T> =
  { notModified: true } | { notModified: false; data: T; etag: string | null }

/**
 * A conditional GET: sends `If-None-Match: etag` when given, and returns `{notModified: true}`
 * on 304, else the data and the response's ETag. Opt-in; only for routes that send an ETag.
 */
export async function getIfChanged<P extends PathsFor<'get'>>(
  path: P,
  options: RequestOptions<P, 'get'>,
  etag: string | null,
): Promise<Conditional<ResponseBody<P, 'get'>>> {
  const res = await send('get', path, options as RawOptions, {
    headers: etag ? { 'If-None-Match': etag } : {},
    // `no-store`: the app's own If-None-Match is the only revalidation. With the server's
    // `no-cache`, the default fetch cache could revalidate by itself and hand us a cached 200
    // for the server's 304, so the code would re-parse and re-merge an unchanged body and,
    // worse, a 304 we asked for could never reach us.
    cache: 'no-store',
  })
  if (res.status === 304) return { notModified: true }
  if (!res.ok) throw new ApiError(res.status, await readDetail(res))
  const data = await readJson<ResponseBody<P, 'get'>>(res)
  return { notModified: false, data, etag: res.headers.get('ETag') }
}

function verb<M extends Method>(method: M) {
  return <P extends PathsFor<M>>(
    path: P,
    ...rest: Record<never, never> extends RequestOptions<P, M>
      ? [options?: RequestOptions<P, M>]
      : [options: RequestOptions<P, M>]
  ): Promise<ResponseBody<P, M>> =>
    request(method, path, (rest[0] ?? {}) as Record<string, unknown>)
}

export const api = {
  get: verb('get'),
  post: verb('post'),
  put: verb('put'),
  patch: verb('patch'),
  delete: verb('delete'),
}
