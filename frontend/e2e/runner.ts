import { execFileSync, spawn, spawnSync } from 'node:child_process'
import { closeSync, mkdirSync, openSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { connect } from 'node:net'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { secrets } from './backend.ts'
import {
  REPO_CACHE_DIR,
  RUNNER_LOG_FILE,
  RUNNER_PID_FILE,
  RUNNER_SOCKET,
  SANDBOX_IMAGE,
  SANDBOX_RUNTIME,
  STATE_DIR,
} from './env.ts'

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const BACKEND_DIR = resolve(REPO_ROOT, 'backend')

function runnerEnv(): Record<string, string> {
  const env: Record<string, string> = {
    PATH: process.env.PATH ?? '',
    HOME: process.env.HOME ?? '',
    AHOY_ENV: 'test',
    AHOY_NO_ENV_FILE: '1',
    ...secrets(),
    REPO_CACHE_DIR,
    AHOY_SANDBOX_RUNTIME: SANDBOX_RUNTIME,
    AHOY_SANDBOX_IMAGE: SANDBOX_IMAGE,
  }
  for (const [k, v] of Object.entries(process.env)) {
    if (k.startsWith('DOCKER_') && v !== undefined) env[k] = v
  }
  return env
}

export function ensureSandboxImage(): void {
  const inspect = spawnSync('docker', ['image', 'inspect', SANDBOX_IMAGE], { stdio: 'pipe' })
  if (inspect.status === 0) return
  execFileSync('docker', ['build', '-t', SANDBOX_IMAGE, resolve(REPO_ROOT, 'runner')], {
    stdio: 'pipe',
    timeout: 15 * 60_000,
  })
}

function readPid(): number | null {
  try {
    const pid = Number(readFileSync(RUNNER_PID_FILE, 'utf8').trim())
    return Number.isInteger(pid) && pid > 1 ? pid : null
  } catch {
    return null
  }
}

function isOurRunner(pid: number): boolean {
  try {
    const cmd = execFileSync('ps', ['-o', 'command=', '-p', String(pid)], { encoding: 'utf8' })
    return cmd.includes('ahoy-runner') && cmd.includes(`--socket ${RUNNER_SOCKET}`)
  } catch {
    return false
  }
}

function socketAccepts(): Promise<boolean> {
  return new Promise((done) => {
    const sock = connect({ path: RUNNER_SOCKET })
    sock.once('connect', () => (sock.destroy(), done(true)))
    sock.once('error', () => done(false))
  })
}

export function tailRunnerLog(lines = 50): string {
  try {
    return readFileSync(RUNNER_LOG_FILE, 'utf8').split('\n').slice(-lines).join('\n')
  } catch {
    return '(no runner log)'
  }
}

export async function startRunner(timeoutMs = 60_000): Promise<void> {
  if (await socketAccepts()) {
    throw new Error(
      `${RUNNER_SOCKET} already accepts connections (another runner?); refusing to start ` +
        'the E2E runner. Nothing was killed.',
    )
  }
  mkdirSync(STATE_DIR, { recursive: true })
  const log = openSync(RUNNER_LOG_FILE, 'a')
  const child = spawn('uv', ['run', 'ahoy-runner', '--socket', RUNNER_SOCKET], {
    cwd: BACKEND_DIR,
    env: runnerEnv(),
    detached: true,
    stdio: ['ignore', log, log],
  })
  closeSync(log)
  child.unref()
  if (child.pid === undefined) throw new Error('could not start ahoy-runner (is uv installed?)')
  writeFileSync(RUNNER_PID_FILE, String(child.pid))
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (await socketAccepts()) return
    if (child.exitCode !== null) break
    await new Promise((r) => setTimeout(r, 200))
  }
  throw new Error(`ahoy-runner did not accept connections on ${RUNNER_SOCKET}`)
}

export async function stopRunner(): Promise<void> {
  const pid = readPid()
  if (pid === null) return
  if (!isOurRunner(pid)) {
    rmSync(RUNNER_PID_FILE, { force: true })
    return
  }
  for (const sig of ['SIGTERM', 'SIGKILL'] as const) {
    try {
      process.kill(-pid, sig)
    } catch {
      break
    }
    const deadline = Date.now() + 10_000
    while (Date.now() < deadline) {
      try {
        process.kill(-pid, 0)
      } catch {
        rmSync(RUNNER_PID_FILE, { force: true })
        return
      }
      await new Promise((r) => setTimeout(r, 100))
    }
  }
  rmSync(RUNNER_PID_FILE, { force: true })
}
