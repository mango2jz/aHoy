import { test as base, expect, type Page } from '@playwright/test'
import { restartBackend } from './backend.ts'

export type MockUser = 'alice' | 'bob' | 'mallory'

/** Sign in through the mock GitHub login route; the session cookie lands in the page's context. */
export async function signIn(page: Page, user: MockUser): Promise<void> {
  const res = await page.request.get(`/auth/mock/login?user=${user}`)
  expect(res.ok(), `mock login for ${user}`).toBe(true)
}

export interface BackendControl {
  /** Kill the managed backend and start it again, waiting for /api/health. */
  restart(): Promise<void>
}

export const test = base.extend<object, { backend: BackendControl }>({
  backend: [
    // Playwright requires the destructured first argument.
    // eslint-disable-next-line no-empty-pattern
    async ({}, use) => {
      await use({ restart: restartBackend })
    },
    { scope: 'worker' },
  ],
})

export { expect }
