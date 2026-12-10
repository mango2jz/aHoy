import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { backendEnv, canaries, makeSecrets, startBackend, stopBackend, tailLog } from './backend.ts'
import { ensureSandboxImage, startRunner, stopRunner, tailRunnerLog } from './runner.ts'
import {
  BACKEND_PORT,
  DB_NAME,
  EXTERNAL_DB,
  LOG_FILE,
  PG_HOST,
  PG_PORT,
  PROMPT_LOG_FILE,
  RUNNER_LOG_FILE,
  SCAN_DIR,
} from './env.ts'

const REPO_ROOT = resolve(import.meta.dirname, '../..')
const BACKEND_DIR = resolve(REPO_ROOT, 'backend')

// Superuser SQL. Local: through the compose container. CI (AHOY_E2E_EXTERNAL_DB=1): psql with
// PGUSER/PGPASSWORD from the environment.
function psql(db: string, sql: string): void {
  const args = ['-X', '-v', 'ON_ERROR_STOP=1', '--dbname', db, '-c', sql]
  if (EXTERNAL_DB) {
    execFileSync('psql', ['--host', PG_HOST, '--port', PG_PORT, ...args], { stdio: 'pipe' })
  } else {
    execFileSync(
      'docker',
      ['compose', 'exec', '-T', 'postgres', 'psql', '--username', 'postgres', ...args],
      { cwd: REPO_ROOT, stdio: 'pipe' },
    )
  }
}

async function waitForPostgres(): Promise<void> {
  const deadline = Date.now() + 60_000
  let last = ''
  while (Date.now() < deadline) {
    try {
      psql('postgres', 'SELECT 1')
      return
    } catch (err) {
      last = err instanceof Error ? err.message : String(err)
    }
    await new Promise((r) => setTimeout(r, 1000))
  }
  throw new Error(`Postgres not ready: ${last}`)
}

function resetDatabase(): void {
  if (!/^[a-z0-9_]+_e2e$/.test(DB_NAME)) {
    throw new Error(`AHOY_E2E_DB_NAME must look like *_e2e (it is dropped): ${DB_NAME}`)
  }
  psql('postgres', `DROP DATABASE IF EXISTS ${DB_NAME} WITH (FORCE)`)
  psql('postgres', `CREATE DATABASE ${DB_NAME} OWNER ahoy_owner`)
  psql('postgres', `REVOKE CONNECT ON DATABASE ${DB_NAME} FROM PUBLIC`)
  psql('postgres', `GRANT CONNECT ON DATABASE ${DB_NAME} TO ahoy_app, ahoy_owner`)
  psql(DB_NAME, 'REVOKE CREATE ON SCHEMA public FROM PUBLIC')
}

export default async function globalSetup(): Promise<void> {
  // Canary secrets (T30). Workers inherit them, so a restarted backend keeps decrypting the
  // stored tokens with the same TOKEN_ENCRYPTION_KEY.
  process.env.AHOY_E2E_SECRETS = JSON.stringify(makeSecrets())
  // A fresh scan directory and fresh logs: the scan covers this run only.
  rmSync(SCAN_DIR, { recursive: true, force: true })
  mkdirSync(SCAN_DIR, { recursive: true })
  // The Link-URL canary (T58): a token in the query string of the URL documents.spec opens. It
  // may live only in the `documents` table; the scan checks everything else.
  process.env.AHOY_E2E_LINK_CANARY = `canary-link-${randomBytes(12).toString('hex')}`
  writeFileSync(
    join(SCAN_DIR, 'manifest.json'),
    JSON.stringify(
      { canaries: canaries(), link_url_canary: process.env.AHOY_E2E_LINK_CANARY },
      null,
      2,
    ),
  )
  rmSync(LOG_FILE, { force: true })
  rmSync(RUNNER_LOG_FILE, { force: true })
  rmSync(PROMPT_LOG_FILE, { force: true })

  if (!EXTERNAL_DB) {
    execFileSync('docker', ['compose', 'up', '-d', 'postgres'], { cwd: REPO_ROOT, stdio: 'pipe' })
  }
  await waitForPostgres()
  await stopBackend() // a leftover child of an aborted run on this port's pid file
  resetDatabase()

  // Alembic as ahoy_owner, like backend/tests/conftest.py (explicit env, not the repo-root .env).
  execFileSync('uv', ['run', 'alembic', 'upgrade', 'head'], {
    cwd: BACKEND_DIR,
    env: backendEnv(),
    stdio: 'pipe',
  })

  // The sandbox runner (T24): image first (built from runner/Dockerfile if missing).
  await stopRunner() // a leftover child of an aborted run
  ensureSandboxImage()
  try {
    await startRunner()
  } catch (err) {
    console.error(`--- last 50 lines of the runner log ---\n${tailRunnerLog(50)}`)
    await stopRunner()
    throw new Error('ahoy-runner failed to start', { cause: err })
  }

  try {
    await startBackend()
  } catch (err) {
    console.error(`--- last 50 lines of the backend log ---\n${tailLog(50)}`)
    await stopBackend()
    await stopRunner()
    throw new Error(`backend on port ${BACKEND_PORT} failed to start`, { cause: err })
  }
}
