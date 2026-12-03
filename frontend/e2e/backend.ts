// Managed `ahoy serve` child: start, stop, restart. Used by global setup/teardown and by
// the worker-scoped `backend` fixture, so the pid lives in a file, not in memory.
import { execFileSync, spawn } from 'node:child_process'
import { connect } from 'node:net'
import { closeSync, mkdirSync, openSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  APP_ORIGIN,
  APP_PASSWORD,
  BACKEND_PORT,
  BACKEND_URL,
  DB_NAME,
  OWNER_PASSWORD,
  PG_HOST,
  PG_PORT,
  LOG_FILE,
  REPO_CACHE_DIR,
  RUNNER_SOCKET,
  PID_FILE,
  STATE_DIR,
} from './env.ts'

const BACKEND_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '../../backend')

function dbUrl(user: string, password: string): string {
  return `postgresql+asyncpg://${user}:${password}@${PG_HOST}:${PG_PORT}/${DB_NAME}`
}

/** Explicit environment only: nothing from the caller's shell (no GEMINI_API_KEY etc.). */
export function backendEnv(tokenKey: string): Record<string, string> {
  return {
    PATH: process.env.PATH ?? '',
    HOME: process.env.HOME ?? '',
    AHOY_ENV: 'test',
    AHOY_NO_ENV_FILE: '1', // never read repo-root or backend/.env
    APP_ORIGIN,
    DATABASE_URL: dbUrl('ahoy_app', APP_PASSWORD),
    MIGRATION_DATABASE_URL: dbUrl('ahoy_owner', OWNER_PASSWORD),
    TOKEN_ENCRYPTION_KEY: tokenKey,
    // Shared with ahoy-runner: the runner bind-mounts snapshots from the same absolute path.
    REPO_CACHE_DIR,
    RUNNER_SOCKET,
  }
}

function tokenKey(): string {
  const key = process.env.AHOY_E2E_TOKEN_KEY
  if (!key) throw new Error('AHOY_E2E_TOKEN_KEY is not set (global setup sets it)')
  return key
}

export async function waitForHealth(timeoutMs = 60_000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  let last = ''
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${BACKEND_URL}/api/health`)
      if (res.ok) return
      last = `status ${res.status}`
    } catch (err) {
      last = String(err)
    }
    await new Promise((r) => setTimeout(r, 250))
  }
  throw new Error(`backend did not become healthy on ${BACKEND_URL}: ${last}`)
}

export function tailLog(lines = 50): string {
  try {
    return readFileSync(LOG_FILE, 'utf8').split('\n').slice(-lines).join('\n')
  } catch {
    return '(no backend log)'
  }
}

export function readPid(): number | null {
  try {
    const pid = Number(readFileSync(PID_FILE, 'utf8').trim())
    return Number.isInteger(pid) && pid > 1 ? pid : null
  } catch {
    return null
  }
}

/** True only if the pid is a live `ahoy serve --port <E2E port>` process. */
function isOurBackend(pid: number): boolean {
  try {
    const cmd = execFileSync('ps', ['-o', 'command=', '-p', String(pid)], { encoding: 'utf8' })
    return cmd.includes('ahoy') && cmd.includes('serve') && cmd.includes(`--port ${BACKEND_PORT}`)
  } catch {
    return false // no such process
  }
}

function portInUse(): Promise<boolean> {
  return new Promise((resolve) => {
    const sock = connect({ host: '127.0.0.1', port: BACKEND_PORT })
    sock.once('connect', () => (sock.destroy(), resolve(true)))
    sock.once('error', () => resolve(false))
  })
}

export async function startBackend(): Promise<void> {
  if (await portInUse()) {
    throw new Error(
      `port ${BACKEND_PORT} is already in use by another process; refusing to start the E2E ` +
        `backend (set AHOY_E2E_BACKEND_PORT to use a different port). Nothing was killed.`,
    )
  }
  mkdirSync(STATE_DIR, { recursive: true })
  // Append per start. The child env holds only the generated token key, which is never logged.
  const log = openSync(LOG_FILE, 'a')
  const child = spawn(
    'uv',
    [
      'run',
      'ahoy',
      'serve',
      '--port',
      String(BACKEND_PORT),
      '--provider',
      'mock',
      '--github',
      'mock',
    ],
    {
      cwd: BACKEND_DIR,
      env: backendEnv(tokenKey()),
      detached: true, // own process group, so stop kills uv and python together
      stdio: ['ignore', log, log],
    },
  )
  closeSync(log)
  child.unref()
  if (child.pid === undefined) throw new Error('could not start the backend (is uv installed?)')
  writeFileSync(PID_FILE, String(child.pid))
  await waitForHealth()
}

/** Kill only the child recorded in the pid file (its whole process group). */
export async function stopBackend(): Promise<void> {
  const pid = readPid()
  if (pid === null) return
  if (!isOurBackend(pid)) {
    rmSync(PID_FILE, { force: true }) // stale or reused pid: never signal it
    return
  }
  for (const sig of ['SIGTERM', 'SIGKILL'] as const) {
    try {
      process.kill(-pid, sig)
    } catch {
      break // group already gone
    }
    const deadline = Date.now() + 5000
    while (Date.now() < deadline) {
      try {
        process.kill(-pid, 0)
      } catch {
        rmSync(PID_FILE, { force: true })
        return
      }
      await new Promise((r) => setTimeout(r, 100))
    }
  }
  rmSync(PID_FILE, { force: true })
}

export async function restartBackend(): Promise<void> {
  await stopBackend()
  await startBackend()
}
