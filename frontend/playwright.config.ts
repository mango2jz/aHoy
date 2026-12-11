import { defineConfig, devices } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { APP_ORIGIN, BACKEND_URL, STATE_DIR, VITE_LOG_FILE, VITE_PORT } from './e2e/env.ts'

mkdirSync(STATE_DIR, { recursive: true })

export default defineConfig({
  testDir: './e2e',
  globalSetup: './e2e/global-setup.ts',
  globalTeardown: './e2e/global-teardown.ts',
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: APP_ORIGIN,
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `npx vite --host 127.0.0.1 --port ${VITE_PORT} --strictPort >> '${VITE_LOG_FILE}' 2>&1`,
    url: APP_ORIGIN,
    reuseExistingServer: false,
    env: { AHOY_BACKEND_URL: BACKEND_URL },
    timeout: 60_000,
  },
})
