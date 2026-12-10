/// <reference lib="dom" />
// T14: the command-mode switch (top bar, Shift+Tab) and the settings page persist per user.
import type { Page } from '@playwright/test'
import { APP_ORIGIN } from './env.ts'
import { expect, openOverview, signIn, test } from './fixtures.ts'

const HEADERS = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' }

async function newSession(page: Page): Promise<string> {
  const created = await page.request.post('/api/sessions', {
    headers: HEADERS,
    data: { repo_id: 7002 }, // fixture/public (mock GitHub)
  })
  expect(created.ok(), await created.text()).toBe(true)
  return ((await created.json()) as { id: string }).id
}

async function storedMode(page: Page): Promise<string> {
  const res = await page.request.get('/api/me/settings')
  return ((await res.json()) as { mode: string }).mode
}

test.afterEach(async ({ page }) => {
  // The user row outlives the test: put alice back on the default.
  const s = await (await page.request.get('/api/me/settings')).json()
  await page.request.put('/api/me/settings', {
    headers: HEADERS,
    data: { mode: 'safe', allowlist: s.default_allowlist, model: s.model },
  })
})

test('switch mode in the top bar, reload: it persisted; Auto is red with its triangle', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, 'alice')
  const id = await newSession(page)
  await page.goto(`/s/${id}`)
  const group = page.getByRole('radiogroup', { name: 'Commands' })
  await expect(group.getByRole('radio', { name: 'Safe' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByText('Remote:')).toBeVisible()

  await group.getByRole('radio', { name: 'Auto' }).click()
  await expect(group.getByRole('radio', { name: 'Auto' })).toHaveAttribute('aria-checked', 'true')
  await expect(group.locator('svg')).toBeVisible() // the triangle
  await expect.poll(() => storedMode(page)).toBe('auto')
  await page.screenshot({ path: 'test-results/modes-auto.png' })

  await page.reload()
  await expect(group.getByRole('radio', { name: 'Auto' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('.seg.is-auto')).toBeVisible()
})

test('a step records the mode in force when it was steered', async ({ page }) => {
  await signIn(page, 'alice')
  await page.request.put('/api/me/settings', {
    headers: HEADERS,
    data: {
      mode: 'read_only',
      allowlist: ['ls'],
      model: ((await (await page.request.get('/api/me/settings')).json()) as { model: string })
        .model,
    },
  })
  const id = await newSession(page)
  await openOverview(page, id)
  await expect
    .poll(async () => {
      const d = (await (await page.request.get(`/api/sessions/${id}`)).json()) as {
        nodes: { kind: string; mode: string | null }[]
      }
      return d.nodes.find((n) => n.kind === 'waypoint')?.mode ?? null
    })
    .toBe('read_only')
})

test('Shift+Tab cycles the mode from the page body but not from a control', async ({ page }) => {
  await signIn(page, 'alice')
  const id = await newSession(page)
  await page.goto(`/s/${id}`)
  const group = page.getByRole('radiogroup', { name: 'Commands' })
  await expect(group.getByRole('radio', { name: 'Safe' })).toHaveAttribute('aria-checked', 'true')
  // Focus is inside a control (the checked radio): Shift+Tab keeps meaning "focus backward".
  await group.getByRole('radio', { name: 'Safe' }).focus()
  await page.keyboard.press('Shift+Tab')
  expect(await storedMode(page)).toBe('safe')
  // Focus on the body: it cycles Safe -> Auto.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press('Shift+Tab')
  await expect(group.getByRole('radio', { name: 'Auto' })).toHaveAttribute('aria-checked', 'true')
  await expect.poll(() => storedMode(page)).toBe('auto')
})

test('the settings page, reached from the avatar menu, saves and survives a reload', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, 'alice')
  await page.goto('/')
  await page.getByRole('button', { name: 'alice' }).click()
  await page.getByRole('menuitem', { name: 'Settings' }).click()
  await expect(page).toHaveURL(/\/settings$/)
  const modes = page.getByRole('radiogroup', { name: 'Command mode' })
  await modes.getByRole('radio', { name: /Read-only/ }).check()
  await page.getByRole('button', { name: 'Remove git blame' }).click()
  await expect.poll(() => storedMode(page)).toBe('read_only')
  await page.screenshot({ path: 'test-results/settings.png', fullPage: true })
  await page.reload()
  await expect(modes.getByRole('radio', { name: /Read-only/ })).toBeChecked()
  await expect(page.getByRole('button', { name: 'Remove git blame' })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Delete my account' })).toHaveCount(1)
})
