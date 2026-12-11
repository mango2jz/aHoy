import { execFileSync, spawn } from 'node:child_process'
import { generateKeyPairSync, randomBytes } from 'node:crypto'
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
  PROMPT_LOG_FILE,
  STATE_DIR,
} from './env.ts'

const BACKEND_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '../../backend')

function dbUrl(user: string, password: string): string {
  return `postgresql+asyncpg://${user}:${password}@${PG_HOST}:${PG_PORT}/${DB_NAME}`
}

export function makeSecrets(): Record<string, string> {
  const hex = (n: number) => randomBytes(n).toString('hex')
  const { privateKey } = generateKeyPairSync('rsa', {
    modulusLength: 2048,
    publicKeyEncoding: { type: 'spki', format: 'pem' },
    privateKeyEncoding: { type: 'pkcs1', format: 'pem' },
  })
  return {
    GEMINI_API_KEY: `AIzaCanaryGemini${hex(16)}`,
    GITHUB_APP_PRIVATE_KEY: privateKey,
    GITHUB_CLIENT_SECRET: `canary_client_secret_${hex(20)}`,
    GOOGLE_CLIENT_SECRET: `canary_google_client_secret_${hex(20)}`,
    GITHUB_WEBHOOK_SECRET: `canary_webhook_secret_${hex(20)}`,
    TOKEN_ENCRYPTION_KEY: randomBytes(32).toString('base64url'),
    AHOY_OWNER_PASSWORD: OWNER_PASSWORD,
    AHOY_APP_PASSWORD: APP_PASSWORD,
  }
}

export function secrets(): Record<string, string> {
  const raw = process.env.AHOY_E2E_SECRETS
  if (!raw) throw new Error('AHOY_E2E_SECRETS is not set (global setup sets it)')
  return JSON.parse(raw) as Record<string, string>
}

export function backendEnv(): Record<string, string> {
  return {
    PATH: process.env.PATH ?? '',
    HOME: process.env.HOME ?? '',
    AHOY_ENV: 'test',
    AHOY_NO_ENV_FILE: '1',
    APP_ORIGIN,
    ...secrets(),
    GOOGLE_CLIENT_ID: 'ahoy-e2e.apps.googleusercontent.com',
    DATABASE_URL: dbUrl('ahoy_app', APP_PASSWORD),
    MIGRATION_DATABASE_URL: dbUrl('ahoy_owner', OWNER_PASSWORD),
    REPO_CACHE_DIR,
    RUNNER_SOCKET,
    AHOY_MOCK_PROMPT_LOG: PROMPT_LOG_FILE,
  }
}

export function canaries(): Record<string, string> {
  const env = backendEnv()
  const names = [...Object.keys(secrets()), 'DATABASE_URL', 'MIGRATION_DATABASE_URL']
  return Object.fromEntries(names.map((n) => [n, env[n] ?? '']))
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
    const pid = Number(readFileSync(PID_FILE, 'utf8').split('\n')[0])
    return Number.isInteger(pid) && pid > 1 ? pid : null
  } catch {
    return null
  }
}

function isOurBackend(pid: number): boolean {
  try {
    const cmd = execFileSync('ps', ['-o', 'command=', '-p', String(pid)], { encoding: 'utf8' })
    return cmd
      .trim()
      .endsWith(`ahoy serve --port ${BACKEND_PORT} --provider mock --github mock --google mock`)
  } catch {
    return false
  }
}

function groupStart(pid: number): string | undefined {
  const [group, ...started] = execFileSync(
    'ps',
    ['-o', 'pgid=', '-o', 'lstart=', '-p', String(pid)],
    { encoding: 'utf8' },
  )
    .trim()
    .split(/\s+/)
  if (Number(group) === pid && started.length > 0) return started.join(' ')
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
      '--google',
      'mock',
    ],
    {
      cwd: BACKEND_DIR,
      env: backendEnv(),
      detached: true,
      stdio: ['ignore', log, log],
    },
  )
  closeSync(log)
  child.unref()
  if (child.pid === undefined) throw new Error('could not start the backend (is uv installed?)')
  writeFileSync(PID_FILE, String(child.pid))
  await waitForHealth()
  const started = groupStart(child.pid)
  if (!started) throw new Error('could not verify the backend process group')
  writeFileSync(PID_FILE, `${child.pid}\n${started}`)
}

export async function stopBackend(): Promise<void> {
  const pid = readPid()
  if (pid === null) return
  if (!isOurBackend(pid)) {
    rmSync(PID_FILE, { force: true })
    return
  }
  for (const sig of ['SIGTERM', 'SIGKILL'] as const) {
    try {
      process.kill(-pid, sig)
    } catch {
      break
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

export async function crashBackend(): Promise<void> {
  const pid = readPid()
  if (pid === null || !isOurBackend(pid)) throw new Error('no owned E2E backend to crash')
  const started = groupStart(pid)
  if (!started || readFileSync(PID_FILE, 'utf8') !== `${pid}\n${started}`) {
    throw new Error('E2E backend process group identity changed')
  }
  process.kill(-pid, 'SIGKILL')
  const deadline = Date.now() + 5000
  while (await portInUse()) {
    if (Date.now() >= deadline) throw new Error('E2E backend still listening after SIGKILL')
    await new Promise((r) => setTimeout(r, 50))
  }
  rmSync(PID_FILE, { force: true })
}
