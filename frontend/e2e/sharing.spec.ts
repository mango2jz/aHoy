/// <reference lib="dom" />
// Phase 6 sharing: the owner's switch, the viewer bar, server-side 403/404, live revocation.
import type { BrowserContext, Page } from '@playwright/test'
import { APP_ORIGIN } from './env.ts'
import { expect, openOverview, signIn, test } from './fixtures.ts'

const H = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' }

interface Detail {
  shared: boolean
  nodes: { id: string; kind: string }[]
  steps: { id: string; status: string }[]
}

async function detail(page: Page, id: string): Promise<Detail> {
  const res = await page.request.get(`/api/sessions/${id}`)
  expect(res.status()).toBe(200)
  return (await res.json()) as Detail
}

async function settled(page: Page, id: string, steps: number): Promise<Detail> {
  await expect
    .poll(
      async () => {
        const d = await detail(page, id)
        return d.steps.length === steps && d.steps.every((s) => s.status === 'done')
      },
      { timeout: 30_000 },
    )
    .toBe(true)
  return detail(page, id)
}

async function setMode(page: Page, mode: 'read_only' | 'safe' | 'auto'): Promise<void> {
  const cur = (await (await page.request.get('/api/me/settings')).json()) as {
    default_allowlist: string[]
    model: string
  }
  const res = await page.request.put('/api/me/settings', {
    headers: H,
    data: { mode, allowlist: cur.default_allowlist, model: cur.model },
  })
  expect(res.ok(), await res.text()).toBe(true)
}

async function user(
  browser: import('@playwright/test').Browser,
  who: 'bob' | 'alice' | 'mallory',
): Promise<{ ctx: BrowserContext; page: Page }> {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  await signIn(page, who)
  return { ctx, page }
}

test.describe.serial('Phase 6: sharing', () => {
  let sessionId = ''
  let unsharedId = ''
  let bob: { ctx: BrowserContext; page: Page }

  test.beforeAll(async ({ browser }) => {
    bob = await user(browser, 'bob')
    const ack = await bob.page.request.post('/api/me/private-repo-notice', { headers: H })
    expect(ack.status()).toBe(204)
    for (const key of ['shared', 'unshared'] as const) {
      const created = await bob.page.request.post('/api/sessions', {
        headers: H,
        data: { repo_id: 7001 }, // fixture/demo (private; bob and alice are members)
      })
      expect(created.ok(), await created.text()).toBe(true)
      const id = ((await created.json()) as { id: string }).id
      if (key === 'shared') sessionId = id
      else unsharedId = id
      await openOverview(bob.page, id)
    }
  })
  test.afterAll(async () => {
    await bob.ctx.close()
  })

  test('S1 owner turns Shared on', async () => {
    const page = bob.page
    await page.goto(`/s/${sessionId}`)
    await page.getByText(/^Nodes \(/).click()
    await expect(
      page.getByRole('list', { name: 'Graph nodes' }).locator('li[data-node-id]').first(),
    ).toBeAttached({ timeout: 30_000 })
    const sw = page.getByRole('switch', { name: 'Shared' })
    await expect(sw).toHaveAttribute('aria-checked', 'false')
    await sw.click()
    await expect(sw).toHaveAttribute('aria-checked', 'true')
    await expect(page.locator('.share-url')).toContainText(`/s/${sessionId}`)
    await expect(page.getByRole('button', { name: 'Copy' })).toBeVisible()
    expect((await detail(page, sessionId)).shared).toBe(true)
  })

  test('S2 + S3 viewer is read-only; steer is 403', async ({ browser }) => {
    const alice = await user(browser, 'alice')
    try {
      const page = alice.page
      await page.goto(`/s/${sessionId}`)
      const bar = page.getByRole('status').filter({ hasText: 'View only' })
      await expect(bar).toBeVisible()
      await expect(bar).toContainText('Shared by bob')
      await expect(page.getByRole('switch')).toHaveCount(0)
      await expect(page.getByRole('radiogroup', { name: 'Commands' })).toHaveCount(0)
      await page.getByText(/^Nodes \(/).click()
      const list = page.getByRole('list', { name: 'Graph nodes' })
      const row = list.locator('li[data-kind="waypoint"] button').first()
      await expect(row).toBeVisible({ timeout: 30_000 })
      await row.focus()
      await page.keyboard.press('Space')
      await expect(page.getByRole('menu')).toHaveCount(0)
      await page.screenshot({ path: 'e2e-evidence/s2-viewer.png' })

      // S3
      const d = await detail(page, sessionId)
      const wp = d.nodes.find((n) => n.kind === 'waypoint')!
      const res = await page.request.post(`/api/sessions/${sessionId}/steer`, {
        headers: H,
        data: { parent_id: wp.id, wedge: 'custom', instruction: 'viewer steer' },
      })
      expect(res.status()).toBe(403)
    } finally {
      await alice.ctx.close()
    }
  })

  test('S4 a user without repo access gets Session not found', async ({ browser }) => {
    const m = await user(browser, 'mallory')
    try {
      await m.page.goto(`/s/${sessionId}`)
      await expect(m.page.getByText('Session not found.')).toBeVisible()
    } finally {
      await m.ctx.close()
    }
  })

  test('S6 an unshared session is not found for alice', async ({ browser }) => {
    const alice = await user(browser, 'alice')
    try {
      await alice.page.goto(`/s/${unsharedId}`)
      await expect(alice.page.getByText('Session not found.')).toBeVisible()
    } finally {
      await alice.ctx.close()
    }
  })

  test('S5 turning sharing off cuts a live viewer within one poll', async ({ browser }) => {
    const alice = await user(browser, 'alice')
    try {
      await alice.page.addInitScript(() => {
        const w = window as unknown as { __es: EventSource[] }
        w.__es = []
        const Orig = window.EventSource
        window.EventSource = class extends Orig {
          constructor(url: string | URL, init?: EventSourceInit) {
            super(url, init)
            w.__es.push(this)
          }
        }
      })
      // The owner steers a slow step (Auto mode, `sleep 6`); the viewer opens the page while it runs.
      await setMode(bob.page, 'auto')
      const d = await detail(bob.page, sessionId)
      const wp = d.nodes.find((n) => n.kind === 'waypoint')!
      const r = await bob.page.request.post(`/api/sessions/${sessionId}/steer`, {
        headers: H,
        data: { parent_id: wp.id, wedge: 'custom', instruction: '[[shell: sleep 6]]' },
      })
      expect(r.status(), await r.text()).toBe(201)
      await alice.page.goto(`/s/${sessionId}`)
      await expect(alice.page.getByRole('status').filter({ hasText: 'View only' })).toBeVisible()
      await expect
        .poll(
          () => alice.page.evaluate(() => (window as unknown as { __es: unknown[] }).__es.length),
          {
            timeout: 10_000,
          },
        )
        .toBeGreaterThan(0)

      await bob.page.goto(`/s/${sessionId}`)
      const sw = bob.page.getByRole('switch', { name: 'Shared' })
      await expect(sw).toHaveAttribute('aria-checked', 'true')
      await sw.click()
      await expect(sw).toHaveAttribute('aria-checked', 'false')

      // The server stops answering alice at once.
      expect((await alice.page.request.get(`/api/sessions/${sessionId}`)).status()).toBe(404)
      // Within one poll (3 s + slack) alice's page says so and closes its streams.
      await alice.page.waitForTimeout(4500)
      const states = await alice.page.evaluate(() =>
        (window as unknown as { __es: EventSource[] }).__es.map((e) => e.readyState),
      )
      expect
        .soft(
          states.every((s) => s === 2),
          `EventSource readyStates ${states}`,
        )
        .toBe(true)
      await expect.soft(alice.page.getByText('Session not found.')).toBeVisible({ timeout: 1000 })

      // Alice's slow step and her next steer complete.
      await settled(bob.page, sessionId, 3)
      await setMode(bob.page, 'safe')
      const again = await bob.page.request.post(`/api/sessions/${sessionId}/steer`, {
        headers: H,
        data: { parent_id: wp.id, wedge: 'custom', instruction: 'after unshare' },
      })
      expect(again.status(), await again.text()).toBe(201)
      await settled(bob.page, sessionId, 4)
    } finally {
      await setMode(bob.page, 'safe')
      await alice.ctx.close()
    }
  })
})
