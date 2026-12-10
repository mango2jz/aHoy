import type { APIResponse, BrowserContext, Page } from '@playwright/test'
import { APP_ORIGIN } from './env.ts'
import { expect, openOverview, signIn, test } from './fixtures.ts'

interface Node {
  id: string
  step_id: string | null
  parent_id: string | null
  kind: string
  tool?: { name: string } | null
  waypoint?: { title: string } | null
}
interface Detail {
  nodes: Node[]
  steps: { id: string; status: string; parent_node_id: string | null; wedge: string }[]
}

const H = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' }
const consoleErrors: string[] = []

function watch(page: Page, label: string): void {
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(`[${label}] console: ${m.text()}`)
  })
  page.on('pageerror', (e) => consoleErrors.push(`[${label}] pageerror: ${e.message}`))
}

async function detail(page: Page, id: string): Promise<Detail> {
  const res = await page.request.get(`/api/sessions/${id}`)
  expect(res.status()).toBe(200)
  return (await res.json()) as Detail
}

async function steer(
  page: Page,
  id: string,
  body: Record<string, unknown>,
  headers: Record<string, string> = H,
): Promise<APIResponse> {
  return page.request.post(`/api/sessions/${id}/steer`, { headers, data: body })
}

function ancestors(nodes: Node[], id: string): string[] {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const out: string[] = []
  let cur = byId.get(id)?.parent_id ?? null
  while (cur) {
    out.push(cur)
    cur = byId.get(cur)?.parent_id ?? null
  }
  return out
}

function parseSse(body: string): { id: string | null; event: string; data: string }[] {
  return body
    .split(/\r?\n\r?\n/)
    .filter((b) => b.trim())
    .map((block) => {
      const f: { id: string | null; event: string; data: string } = {
        id: null,
        event: '',
        data: '',
      }
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith('id:')) f.id = line.slice(3).trim()
        else if (line.startsWith('event:')) f.event = line.slice(6).trim()
        else if (line.startsWith('data:')) f.data += line.slice(5).trim()
      }
      return f
    })
    .filter((e) => e.event)
}

async function openNodes(page: Page) {
  await page.getByText(/^Nodes \(/).click()
  return page.getByRole('list', { name: 'Graph nodes' })
}

test.describe.serial('Phase 3: first steer end to end', () => {
  let sessionId = ''
  let overviewId = ''
  let stepA = ''
  let stepB = ''
  let liveUpdateError = ''
  let page: Page
  let ctx: BrowserContext

  test.beforeAll(async ({ browser }) => {
    ctx = await browser.newContext()
    page = await ctx.newPage()
    watch(page, 'alice')
  })
  test.afterAll(async () => {
    await ctx.close()
    if (consoleErrors.length) console.log('CONSOLE ERRORS:\n' + consoleErrors.join('\n'))
    else console.log('CONSOLE ERRORS: none')
  })

  test('1 Overview via UI', async () => {
    await signIn(page, 'alice')
    await page.goto('/')
    await page.getByRole('button', { name: 'New session' }).click()
    const picker = page.getByRole('dialog', { name: 'New session' })
    await picker.getByLabel('Search repositories').fill('public')
    await picker.getByRole('button', { name: /fixture\/public/ }).click()
    await picker.getByRole('button', { name: 'Open repo' }).click()
    await expect(page).toHaveURL(/\/s\/[^/]+$/)
    sessionId = page.url().split('/s/')[1]!
    await expect.poll(async () => (await detail(page, sessionId)).steps[0]?.status).toBe('done')
    const fresh = await detail(page, sessionId)
    expect(fresh.steps.map((step) => step.wedge)).toEqual(['intake'])
    expect(fresh.nodes.map((node) => node.kind)).toEqual(['root', 'tool', 'intake'])
    overviewId = await openOverview(page, sessionId)
    const d = await detail(page, sessionId)
    expect(d.steps.map((step) => step.wedge)).toEqual(['intake', 'overview'])
    expect(d.nodes.map((n) => n.kind)).toEqual(['root', 'tool', 'intake', 'tool', 'waypoint'])
  })

  test('2 Panel', async () => {
    const nodes = page.getByRole('list', { name: 'Graph nodes' })
    if (!(await nodes.isVisible())) await openNodes(page)
    const side = page.getByRole('complementary', { name: 'Selected node' })
    await nodes.getByRole('button', { name: 'Mock answer' }).click()
    await expect(side.getByRole('heading', { name: 'Mock answer' })).toBeVisible()
    await expect(side.getByText('This answer comes from the mock provider.')).toBeVisible()
    await expect(side.getByRole('heading', { name: 'Route of this step' })).toHaveCount(1)
  })

  test('3 Branching via API', async () => {
    const a = await steer(page, sessionId, {
      parent_id: overviewId,
      wedge: 'custom',
      instruction: 'first',
    })
    expect(a.status(), await a.text()).toBe(201)
    stepA = ((await a.json()) as { step_id: string }).step_id
    const b = await steer(page, sessionId, {
      parent_id: overviewId,
      wedge: 'custom',
      instruction: 'second',
    })
    expect(b.status(), await b.text()).toBe(201)
    stepB = ((await b.json()) as { step_id: string }).step_id
    expect(stepB).not.toBe(stepA)

    // No reload: the live graph should pick the new nodes up. Soft, so the remaining
    // checks still run; then reload to verify the stored tree.
    liveUpdateError = await expect(page.getByText(/^Nodes \(5\)/))
      .toBeVisible({ timeout: 10_000 })
      .then(() => '')
      .catch((e: Error) => e.message.split('\n')[0]!)
    await expect
      .poll(async () => (await detail(page, sessionId)).steps.map((s) => s.status))
      .toEqual(['done', 'done', 'done', 'done'])
    await page.reload()
    await openNodes(page)
    await expect(
      page.getByRole('list', { name: 'Graph nodes' }).locator('li[data-kind="waypoint"]'),
    ).toHaveCount(3)
    const d = await detail(page, sessionId)
    const wa = d.nodes.find((n) => n.step_id === stepA && n.kind === 'waypoint')!
    const wb = d.nodes.find((n) => n.step_id === stepB && n.kind === 'waypoint')!
    await page
      .getByRole('list', { name: 'Graph nodes' })
      .locator(`li[data-node-id="${wa.id}"] button`)
      .click()
    const side = page.getByRole('complementary', { name: 'Selected node' })
    await side.locator('.route-list button').first().click()
    await expect(side.getByRole('heading', { name: 'list_dir' })).toBeVisible()
    await expect(side.getByRole('heading', { name: 'Arguments' })).toBeVisible()
    await expect(side.getByRole('heading', { name: 'Output' })).toBeVisible()
    const out = (await side.getByTestId('tool-output').textContent()) ?? ''
    expect(out.trim().length).toBeGreaterThan(0)
    const chain = [overviewId, ...ancestors(d.nodes, overviewId)]
    for (const w of [wa, wb]) {
      expect(ancestors(d.nodes, w.id)).toEqual(expect.arrayContaining(chain))
    }
    expect(ancestors(d.nodes, wa.id)).not.toContain(wb.id)
    expect(ancestors(d.nodes, wb.id)).not.toContain(wa.id)
  })

  test('4 SSE replay and resume', async () => {
    const full = await page.request.get(`/api/steps/${stepA}/events`)
    expect(full.status()).toBe(200)
    const ev = parseSse(await full.text())
    console.log('SSE full: ' + ev.map((e) => `${e.id}/${e.event}`).join(', '))
    expect(ev[0]!.event).toBe('status')
    expect(ev[0]!.data).toContain('"status":"done"')
    const rest = ev.slice(1)
    expect(rest.map((e) => e.event)).toEqual(['tool_done', 'waypoint'])
    expect(rest[0]!.id).toBe('2')
    expect(rest[1]!.id).toBe('4') // waypoint follows tool_done (2)

    const resumed = await page.request.get(`/api/steps/${stepA}/events`, {
      headers: { 'Last-Event-ID': '2' },
    })
    const ev2 = parseSse(await resumed.text())
    console.log('SSE resumed: ' + ev2.map((e) => `${e.id}/${e.event}`).join(', '))
    expect(ev2[0]!.event).toBe('status')
    expect(ev2.slice(1).map((e) => e.event)).toEqual(['waypoint'])
  })

  test('5 Persistence', async ({ backend, browser }) => {
    const snapshot = async (p: Page): Promise<string[]> => {
      const nodes = await openNodes(p)
      await expect(p.getByText(/^Nodes \(5\)/)).toBeVisible({ timeout: 30_000 })
      return nodes.locator('li button').allTextContents()
    }
    const before = await detail(page, sessionId)
    await page.reload()
    const t1 = await snapshot(page)
    expect(t1).toHaveLength(5)
    await backend.restart()
    await page.reload()
    const t2 = await snapshot(page)
    expect(t2).toEqual(t1)
    expect((await detail(page, sessionId)).nodes.map((n) => n.id)).toEqual(
      before.nodes.map((n) => n.id),
    )
    const ctx2 = await browser.newContext()
    const p2 = await ctx2.newPage()
    watch(p2, 'alice2')
    await signIn(p2, 'alice')
    await p2.goto(`/s/${sessionId}`)
    expect(await snapshot(p2)).toEqual(t1)
    await ctx2.close()
  })

  test('6 Authz', async ({ browser }) => {
    const bctx = await browser.newContext()
    const bp = await bctx.newPage()
    await signIn(bp, 'bob')
    await bp.goto(`/s/${sessionId}`)
    await expect(bp.getByText('Session not found.')).toBeVisible()
    expect((await bp.request.get(`/api/sessions/${sessionId}`)).status()).toBe(404)
    expect((await bp.request.get(`/api/steps/${stepA}/events`)).status()).toBe(404)
    const r = await steer(bp, sessionId, {
      parent_id: overviewId,
      wedge: 'custom',
      instruction: 'x',
    })
    expect(r.status()).toBe(404)
    await bctx.close()

    const octx = await browser.newContext()
    const op = await octx.newPage()
    expect((await op.request.get('/api/me')).status()).toBe(401)
    await op.goto(`/s/${sessionId}`)
    await expect(op).toHaveURL(/\/signin/)
    await octx.close()
    expect((await detail(page, sessionId)).steps).toHaveLength(4)
  })

  test('7 Validation', async () => {
    const d0 = await detail(page, sessionId)
    const root = d0.nodes.find((n) => n.kind === 'root')!.id
    const bad = await steer(page, sessionId, {
      parent_id: root,
      wedge: 'custom',
      instruction: 'x',
    })
    expect(bad.status()).toBe(422)
    expect(await bad.text()).toContain('bad_parent')
    const empty = await steer(page, sessionId, {
      parent_id: overviewId,
      wedge: 'custom',
      instruction: '',
    })
    expect(empty.status(), await empty.text()).toBe(422)
    const nocsrf = await steer(
      page,
      sessionId,
      { parent_id: overviewId, wedge: 'custom', instruction: 'x' },
      { Origin: APP_ORIGIN },
    )
    expect(nocsrf.status()).toBe(403)
    const d1 = await detail(page, sessionId)
    expect(d1.steps).toHaveLength(d0.steps.length)
    expect(d1.nodes).toHaveLength(d0.nodes.length)
  })

  test('9 Console errors collected', () => {
    expect(consoleErrors, consoleErrors.join('\n')).toEqual([])
  })

  test('3b Live update without reload', () => {
    // Steps started elsewhere (here: the API in test 3) are picked up by the page's 3 s
    // re-fetch of the session and followed live, so their nodes appear without a reload.
    expect(liveUpdateError, 'page showed steer nodes without reload').toBe('')
  })
})
