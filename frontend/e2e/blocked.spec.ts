/// <reference lib="dom" />
/// <reference lib="dom.iterable" />
// Phase 5: the command gate end to end (blocked dots, real sandbox output, modes, Allow blocked…).
// The mock provider runs `[[shell: <command>]]` from a Custom… steer; an Allow blocked… step runs
// exactly the allowed command. Set AHOY_E2E_SHOTS=<dir> to also save screenshots.
import type { BrowserContext, Page } from '@playwright/test'
import { APP_ORIGIN } from './env.ts'
import { expect, openOverview, signIn, test } from './fixtures.ts'

const HEADERS = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' }
const SHOTS = process.env.AHOY_E2E_SHOTS

interface Node {
  id: string
  step_id: string | null
  parent_id: string | null
  kind: string
  tool?: { name: string; output: string; approved_by: string | null } | null
  blocked?: { command: string } | null
}
interface Detail {
  nodes: Node[]
  steps: { id: string; status: string; parent_node_id: string | null }[]
}

async function detail(page: Page, id: string): Promise<Detail> {
  const res = await page.request.get(`/api/sessions/${id}`)
  expect(res.status()).toBe(200)
  return (await res.json()) as Detail
}

async function setMode(page: Page, mode: 'read_only' | 'safe' | 'auto'): Promise<void> {
  const s = (await (await page.request.get('/api/me/settings')).json()) as {
    default_allowlist: string[]
    model: string
  }
  const res = await page.request.put('/api/me/settings', {
    headers: HEADERS,
    data: { mode, allowlist: s.default_allowlist, model: s.model },
  })
  expect(res.ok(), await res.text()).toBe(true)
}

async function shot(page: Page, name: string): Promise<void> {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` })
}

async function openNodes(page: Page) {
  const list = page.getByRole('list', { name: 'Graph nodes' })
  if (!(await list.isVisible())) await page.getByText(/^Nodes \(/).click()
  return list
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

/** Open the wheel on the k-th waypoint row with Space, move to `label`, Enter (and type `text`). */
async function steer(page: Page, k: number, label: string, text?: string): Promise<void> {
  const list = await openNodes(page)
  await list.locator('li[data-kind="waypoint"] button').nth(k).focus()
  await page.keyboard.press('Space')
  await expect(page.getByRole('menu', { name: /^Steering wheel for/ })).toBeVisible()
  for (let i = 0; i < 9; i++) {
    const cur = await page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? '')
    if (cur === label) break
    await page.keyboard.press('ArrowRight')
  }
  await expect(page.getByRole('menuitem', { name: label })).toBeFocused()
  await page.keyboard.press('Enter')
  if (text !== undefined) {
    await page.getByLabel('Your instruction').fill(text)
    await page.keyboard.press('Enter')
  }
  await expect(page.getByRole('menu')).toHaveCount(0)
}

test.describe.serial('Phase 5: blocked commands and modes', () => {
  let page: Page
  let ctx: BrowserContext
  let sessionId = ''
  let steps = 2 // Intake and the seeded Overview
  let aliceId = ''
  let blockedWp = -1 // waypoint index of the `echo hi | cat` step (C4)

  /** Steer Custom… from the Overview with `[[shell: cmd]]`; returns the new step's nodes. */
  async function shellStep(cmd: string, parentIdx = 0): Promise<Node[]> {
    const before = await detail(page, sessionId)
    await steer(page, parentIdx, 'Custom…', `[[shell: ${cmd}]]`)
    steps += 1
    const after = await settled(page, sessionId, steps)
    const added = after.nodes.filter((n) => !before.nodes.some((o) => o.id === n.id))
    expect(added.at(-1)?.kind, `${cmd}: the step ends in a waypoint`).toBe('waypoint')
    return added
  }

  test.beforeAll(async ({ browser }) => {
    ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    page = await ctx.newPage()
    await signIn(page, 'alice')
    aliceId = ((await (await page.request.get('/api/me')).json()) as { id: string }).id
    await setMode(page, 'safe')
    const created = await page.request.post('/api/sessions', {
      headers: HEADERS,
      data: { repo_id: 7002 }, // fixture/public (mock GitHub)
    })
    expect(created.ok(), await created.text()).toBe(true)
    sessionId = ((await created.json()) as { id: string }).id
    await settled(page, sessionId, 1)
    await openOverview(page, sessionId)
    await expect(page.getByRole('radiogroup', { name: 'Commands' })).toBeVisible()
  })
  test.afterAll(async () => {
    await setMode(page, 'safe')
    await ctx.close()
  })

  test('C1 Safe: a compound command is blocked, the step still ends in a waypoint', async () => {
    const added = await shellStep('ls; rm -rf x')
    expect(added.map((n) => n.kind)).toEqual(['tool', 'blocked', 'waypoint'])
    const list = await openNodes(page)
    await expect(list.locator('li[data-kind="blocked"]')).toHaveCount(0)
    await list.locator('li[data-kind="waypoint"] button').last().click()
    await expect(page.locator('.badge-blocked')).toContainText('1 blocked')
    await expect(page.locator('.badge-blocked svg line')).toBeVisible() // the slash
    await shot(page, 'c-blocked-waypoint')
    // The blocked call is listed on its waypoint, while the graph contains only knowledge nodes.
    await page
      .getByRole('complementary', { name: 'Selected node' })
      .locator('.route-list li.blk button')
      .click()
    await expect(page.getByText('This command was blocked and did not run.')).toBeVisible()
  })

  test('C2 Safe: git log runs in the sandbox and shows real output', async () => {
    const added = await shellStep('git log --oneline -3')
    expect(added.map((n) => n.kind)).toEqual(['tool', 'tool', 'waypoint'])
    const shell = added[1]!
    expect(shell.tool?.name).toBe('shell')
    expect(shell.tool?.output).not.toMatch(/sandbox unavailable|unavailable|error/i)
    expect(shell.tool?.output.trim().length).toBeGreaterThan(0)
    const list = await openNodes(page)
    const waypoint = added.find((node) => node.kind === 'waypoint')!
    await list.locator(`li[data-node-id="${waypoint.id}"] button`).click()
    await page
      .getByRole('complementary', { name: 'Selected node' })
      .locator('.route-list li')
      .filter({ hasText: 'git log --oneline -3' })
      .getByRole('button')
      .click()
    await expect(page.getByTestId('tool-output')).not.toBeEmpty()
    await expect(page.getByTestId('tool-output')).not.toContainText(/unavailable/i)
  })

  test('C3 Read-only blocks ls; Auto blocks .env by name and runs a pipe; Auto badge is red', async () => {
    await setMode(page, 'read_only')
    let added = await shellStep('ls')
    expect(added.map((n) => n.kind)).toEqual(['tool', 'blocked', 'waypoint'])

    await setMode(page, 'auto')
    await page.reload()
    const group = page.getByRole('radiogroup', { name: 'Commands' })
    await expect(group.getByRole('radio', { name: 'Auto' })).toHaveAttribute('aria-checked', 'true')
    await expect(page.locator('.seg.is-auto')).toBeVisible()
    await expect(group.locator('svg')).toBeVisible() // the triangle
    await shot(page, 'b-topbar-auto')
    added = await shellStep('cat .env')
    expect(added.map((n) => n.kind)).toEqual(['tool', 'blocked', 'waypoint'])
    added = await shellStep('ls | wc -l')
    expect(added.map((n) => n.kind)).toEqual(['tool', 'tool', 'waypoint'])
    expect(added[1]!.tool?.output.trim()).toMatch(/^\d+$/)
  })

  test('C4 Allow blocked… runs the exact command once, approved_by the owner', async () => {
    await setMode(page, 'safe')
    await page.reload()
    await expect(page.getByRole('radio', { name: 'Safe' })).toHaveAttribute('aria-checked', 'true')
    await shot(page, 'b-topbar-safe')
    const added = await shellStep('echo hi | cat')
    expect(added.map((n) => n.kind)).toEqual(['tool', 'blocked', 'waypoint'])
    const list = await openNodes(page)
    await expect(list.locator(`li[data-node-id="${added.at(-1)!.id}"]`)).toBeVisible()
    blockedWp = await list
      .locator('li[data-kind="waypoint"]')
      .count()
      .then((n) => n - 1)

    // The wedge is present in Safe.
    await list.locator('li[data-kind="waypoint"] button').nth(blockedWp).click()
    await list.locator('li[data-kind="waypoint"] button').nth(blockedWp).focus()
    await page.keyboard.press('Space')
    await expect(page.getByRole('menuitem', { name: 'Allow blocked…' })).toBeVisible()
    for (let i = 0; i < 9; i++) {
      const cur = await page.evaluate(() => document.activeElement?.getAttribute('aria-label'))
      if (cur === 'Allow blocked…') break
      await page.keyboard.press('ArrowRight')
    }
    await expect(page.getByText('Runs once, exactly:')).toBeVisible()
    await shot(page, 'd-wheel-allow')
    await page.keyboard.press('Escape')
    await expect(page.getByRole('menu')).toHaveCount(0)

    const before = await detail(page, sessionId)
    await steer(page, blockedWp, 'Allow blocked…')
    steps += 1
    const after = await settled(page, sessionId, steps)
    const fresh = after.nodes.filter((n) => !before.nodes.some((o) => o.id === n.id))
    expect(fresh.map((n) => n.kind)).toEqual(['tool', 'tool', 'waypoint'])
    const run = fresh[1]!
    expect(run.tool?.name).toBe('shell')
    expect(run.tool?.output.trim()).toBe('hi')
    expect(run.tool?.approved_by).toBe(aliceId)
    // Nothing else in the step ran with an approval.
    expect(fresh[0]!.tool?.approved_by ?? null).toBeNull()
    const waypoint = fresh.find((node) => node.kind === 'waypoint')!
    await list.locator(`li[data-node-id="${waypoint.id}"] button`).click()
    await page
      .getByRole('complementary', { name: 'Selected node' })
      .locator('.route-list li')
      .filter({ hasText: 'echo hi | cat' })
      .getByRole('button')
      .click()
    await expect(page.getByTestId('tool-output')).toContainText('hi')
  })

  test('C4b the Allow blocked… wedge is absent in read_only and auto', async () => {
    for (const mode of ['read_only', 'auto'] as const) {
      await setMode(page, mode)
      await page.reload()
      const list = await openNodes(page)
      await expect(list.locator('li[data-kind="waypoint"]').nth(blockedWp)).toBeAttached()
      await list.locator('li[data-kind="waypoint"] button').nth(blockedWp).focus()
      await page.keyboard.press('Space')
      await expect(page.getByRole('menu', { name: /^Steering wheel for/ })).toBeVisible()
      await expect(page.getByRole('menuitem', { name: 'Deeper' })).toBeVisible()
      await expect(page.getByRole('menuitem', { name: 'Allow blocked…' }), mode).toHaveCount(0)
      await page.keyboard.press('Escape')
      await expect(page.getByRole('menu')).toHaveCount(0)
    }
    await setMode(page, 'safe')
  })

  test('C5 API negatives: bad_allow_command and 404 for another user', async ({ browser }) => {
    const d = await detail(page, sessionId)
    const wp = d.nodes.filter((n) => n.kind === 'waypoint')[0]!
    const res = await page.request.post(`/api/sessions/${sessionId}/steer`, {
      headers: HEADERS,
      data: {
        parent_id: wp.id,
        wedge: 'allow_blocked',
        instruction: 'x',
        allow_command: 'never-blocked --nope',
      },
    })
    expect(res.status()).toBe(422)
    expect(JSON.stringify(await res.json())).toContain('bad_allow_command')

    const bobCtx = await browser.newContext()
    const bob = await bobCtx.newPage()
    await signIn(bob, 'bob')
    const got = await bob.request.get(`/api/sessions/${sessionId}`)
    expect(got.status()).toBe(404)
    const steered = await bob.request.post(`/api/sessions/${sessionId}/steer`, {
      headers: HEADERS,
      data: { parent_id: wp.id, wedge: 'deeper', instruction: 'x' },
    })
    expect(steered.status()).toBe(404)
    await bobCtx.close()
  })

  test('C6 Shift+Tab cycles from the body; inside a settings input it moves focus back', async () => {
    await setMode(page, 'safe')
    await page.goto(`/s/${sessionId}`)
    const group = page.getByRole('radiogroup', { name: 'Commands' })
    await expect(group.getByRole('radio', { name: 'Safe' })).toHaveAttribute('aria-checked', 'true')
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
    await page.keyboard.press('Shift+Tab')
    await expect(group.getByRole('radio', { name: 'Auto' })).toHaveAttribute('aria-checked', 'true')
    await setMode(page, 'safe')

    await page.goto('/settings')
    await expect(page.getByRole('radiogroup', { name: 'Command mode' })).toBeVisible()
    await shot(page, 'a-settings')
    const input = page.locator('main input, .settings input').last()
    await input.focus()
    const before = await page.evaluate(() => document.activeElement?.outerHTML ?? '')
    await page.keyboard.press('Shift+Tab')
    const after = await page.evaluate(() => document.activeElement?.outerHTML ?? '')
    expect(after).not.toBe(before)
    expect(await (await page.request.get('/api/me/settings')).json()).toMatchObject({
      mode: 'safe',
    })
  })
})
