import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

export const BACKEND_PORT = Number(process.env.AHOY_E2E_BACKEND_PORT ?? 4318)
export const VITE_PORT = Number(process.env.AHOY_E2E_VITE_PORT ?? 5174)
export const APP_ORIGIN = `http://127.0.0.1:${VITE_PORT}`
export const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`
export const DB_NAME = process.env.AHOY_E2E_DB_NAME ?? 'ahoy_e2e'
export const EXTERNAL_DB = process.env.AHOY_E2E_EXTERNAL_DB === '1'

export const OWNER_PASSWORD = process.env.AHOY_OWNER_PASSWORD ?? 'ahoy_owner_dev'
export const APP_PASSWORD = process.env.AHOY_APP_PASSWORD ?? 'ahoy_app_dev'
export const PG_HOST = process.env.AHOY_E2E_PG_HOST ?? '127.0.0.1'
export const PG_PORT = process.env.AHOY_E2E_PG_PORT ?? '5432'

export const STATE_DIR = join(tmpdir(), `ahoy-e2e-${BACKEND_PORT}`)
export const PID_FILE = join(STATE_DIR, 'backend.pid')
export const LOG_FILE = join(STATE_DIR, 'backend.log')
export const VITE_LOG_FILE = join(STATE_DIR, 'vite.log')
export const PROMPT_LOG_FILE = join(STATE_DIR, 'prompts.jsonl')

export const REPO_CACHE_DIR =
  process.env.AHOY_E2E_REPO_CACHE_DIR ?? resolve(import.meta.dirname, '../../backend/.repo-cache')

export const RUNNER_SOCKET = join(STATE_DIR, 'runner', 'r.sock')
export const RUNNER_PID_FILE = join(STATE_DIR, 'runner.pid')
export const RUNNER_LOG_FILE = join(STATE_DIR, 'runner.log')
export const SANDBOX_IMAGE = process.env.AHOY_SANDBOX_IMAGE ?? 'ahoy-sandbox:local'
export const SANDBOX_RUNTIME = process.env.AHOY_SANDBOX_RUNTIME ?? 'runc'

export const SCAN_DIR =
  process.env.AHOY_SCAN_DIR ?? resolve(import.meta.dirname, '../e2e-artifacts/secret-scan')

export function linkCanary(): string {
  const value = process.env.AHOY_E2E_LINK_CANARY
  if (!value) throw new Error('AHOY_E2E_LINK_CANARY is not set (global setup sets it)')
  return value
}
