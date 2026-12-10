// Stop the backend and runner. First (T30), leave everything the secret-leak scan needs in
// SCAN_DIR: a sandbox `env` capture, every public table as `ahoy_owner`, the logs, and the
// cookie values seen (merged into the manifest). backend/tests/test_secret_scan.py scans it.
import { execFileSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { stopBackend } from './backend.ts'
import { headerText, record, recordSetCookies } from './scan.ts'
import { stopRunner } from './runner.ts'
import {
  APP_ORIGIN,
  BACKEND_URL,
  DB_NAME,
  LOG_FILE,
  OWNER_PASSWORD,
  PROMPT_LOG_FILE,
  PG_HOST,
  PG_PORT,
  RUNNER_LOG_FILE,
  SCAN_DIR,
  VITE_LOG_FILE,
} from './env.ts'

const BACKEND_DIR = resolve(import.meta.dirname, '../../backend')
const HEADERS = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1', 'Content-Type': 'application/json' }

interface Detail {
  nodes: {
    id: string
    step_id: string | null
    kind: string
    tool?: { name: string; output: string } | null
  }[]
  steps: { id: string; status: string }[]
}

/** A mock user's own API client against the backend (its cookie recorded like the browser's). */
async function apiClient(user: string) {
  const login = await fetch(`${BACKEND_URL}/auth/mock/login?user=${user}`, { redirect: 'manual' })
  const setCookies = login.headers.getSetCookie()
  record(
    'api-bodies.log',
    `teardown GET /auth/mock/login?user=${user} ${login.status}`,
    headerText([...login.headers].map(([name, value]) => ({ name, value }))),
  )
  recordSetCookies(
    setCookies.map((value) => ({ name: 'set-cookie', value })),
    login.url,
  )
  const cookie = setCookies.map((c) => c.split(';', 1)[0]).join('; ')
  if (!cookie) throw new Error(`mock login for ${user} set no cookie (status ${login.status})`)
  return async (method: string, path: string, body?: unknown): Promise<Response> => {
    const res = await fetch(`${BACKEND_URL}${path}`, {
      method,
      headers: { ...HEADERS, Cookie: cookie },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    const text = await res.clone().text()
    const sse = (res.headers.get('content-type') ?? '').includes('text/event-stream')
    record(sse ? 'sse.log' : 'api-bodies.log', `teardown ${method} ${path} ${res.status}`, text)
    if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${text.slice(0, 200)}`)
    return res
  }
}

async function settled(
  call: Awaited<ReturnType<typeof apiClient>>,
  id: string,
  steps: number,
): Promise<Detail> {
  const deadline = Date.now() + 60_000
  while (Date.now() < deadline) {
    const d = (await (await call('GET', `/api/sessions/${id}`)).json()) as Detail
    if (d.steps.length === steps && d.steps.every((s) => s.status === 'done')) return d
    await new Promise((r) => setTimeout(r, 500))
  }
  throw new Error(`session ${id} did not settle at ${steps} steps`)
}

/**
 * One real step whose shell call is `env` (the mock provider's `[[shell: env]]`), in Auto mode
 * so it runs: backend -> ahoy-runner -> docker exec with the scrubbed environment.
 */
async function captureSandboxEnv(): Promise<void> {
  const call = await apiClient('alice')
  const s = (await (await call('GET', '/api/me/settings')).json()) as {
    mode: string
    allowlist: string[]
    model: string
  }
  await call('PUT', '/api/me/settings', { mode: 'auto', allowlist: s.allowlist, model: s.model })
  try {
    const created = (await (await call('POST', '/api/sessions', { repo_id: 7002 })).json()) as {
      id: string
    }
    await settled(call, created.id, 1)
    await call('POST', `/api/sessions/${created.id}/intake`, {}) // skip the Intake
    const overview = await settled(call, created.id, 2)
    const waypointId = overview.nodes.find((n) => n.kind === 'waypoint')?.id
    if (!waypointId) throw new Error('the Overview made no waypoint')
    const steer = (await (
      await call('POST', `/api/sessions/${created.id}/steer`, {
        parent_id: waypointId,
        wedge: 'custom',
        instruction: '[[shell: env]]',
      })
    ).json()) as { step_id: string }
    const done = await settled(call, created.id, 3)
    const stepId = steer.step_id
    await call('GET', `/api/steps/${stepId}/events`) // the finished stream, recorded as SSE
    const shell = done.nodes.find((n) => n.step_id === stepId && n.tool?.name === 'shell')
    if (!shell?.tool) throw new Error('the env step made no shell call')
    writeFileSync(join(SCAN_DIR, 'sandbox-env.txt'), shell.tool.output)
  } finally {
    await call('PUT', '/api/me/settings', { mode: s.mode, allowlist: s.allowlist, model: s.model })
  }
}

// Every base table of the public schema (discovered, not listed), all rows, COPY text format.
const DUMP_SCRIPT = `
import asyncio, json, os, sys
import asyncpg

async def main(out):
    conn = await asyncpg.connect(os.environ["AHOY_SCAN_DSN"])
    try:
        names = [r[0] for r in await conn.fetch(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1")]
        rows = {}
        for name in names:
            await conn.copy_from_table(name, schema_name="public",
                                       output=os.path.join(out, name + ".txt"), format="text")
            rows[name] = await conn.fetchval(
                'SELECT count(*) FROM public."%s"' % name.replace('"', '""'))
        with open(os.path.join(out, "tables.json"), "w") as f:
            json.dump({"tables": names, "rows": rows}, f, indent=2)
    finally:
        await conn.close()

asyncio.run(main(sys.argv[1]))
`

function dumpDatabase(): void {
  const out = join(SCAN_DIR, 'db')
  mkdirSync(out, { recursive: true })
  const dsn = `postgresql://ahoy_owner:${encodeURIComponent(OWNER_PASSWORD)}@${PG_HOST}:${PG_PORT}/${DB_NAME}`
  execFileSync('uv', ['run', 'python', '-c', DUMP_SCRIPT, out], {
    cwd: BACKEND_DIR,
    env: { PATH: process.env.PATH ?? '', HOME: process.env.HOME ?? '', AHOY_SCAN_DSN: dsn },
    stdio: 'pipe',
  })
}

function copyLogs(): void {
  const out = join(SCAN_DIR, 'logs')
  mkdirSync(out, { recursive: true })
  for (const [src, name] of [
    [LOG_FILE, 'backend.log'],
    [RUNNER_LOG_FILE, 'runner.log'],
    [VITE_LOG_FILE, 'vite.log'],
    [PROMPT_LOG_FILE, 'prompts.jsonl'],
  ] as const) {
    if (existsSync(src)) copyFileSync(src, join(out, name))
  }
}

/** Merge the cookie values seen during the run into the manifest and mark it complete. */
function finishManifest(errors: string[]): void {
  const path = join(SCAN_DIR, 'manifest.json')
  const manifest = JSON.parse(readFileSync(path, 'utf8')) as Record<string, unknown>
  const jar = join(SCAN_DIR, 'cookies.jsonl')
  const lines = existsSync(jar) ? readFileSync(jar, 'utf8').split('\n').filter(Boolean) : []
  const values = new Set(lines.map((l) => (JSON.parse(l) as { value: string }).value))
  manifest.cookies = [...values]
  manifest.errors = errors
  manifest.complete = errors.length === 0
  writeFileSync(path, JSON.stringify(manifest, null, 2))
}

export default async function globalTeardown(): Promise<void> {
  const errors: string[] = []
  const step = async (name: string, fn: () => unknown) => {
    try {
      await fn()
    } catch (err) {
      const msg = `${name}: ${err instanceof Error ? err.message : String(err)}`
      errors.push(msg)
      console.error(`secret-scan teardown: ${msg}`)
    }
  }
  if (existsSync(join(SCAN_DIR, 'manifest.json'))) {
    await step('sandbox env capture', captureSandboxEnv)
    await step('database dump', dumpDatabase) // after the env step, so its rows are in it
  }
  await stopBackend()
  await stopRunner()
  if (existsSync(join(SCAN_DIR, 'manifest.json'))) {
    await step('logs', copyLogs) // after stopping: the logs are complete
    await step('manifest', () => finishManifest(errors))
  }
}
