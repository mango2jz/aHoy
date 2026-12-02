/// <reference lib="dom" />
/// <reference lib="dom.iterable" />
// Criterion 6 is measured on the Graph-nodes list row (a proxy for the canvas dot, which is drawn
// on canvas in the same React commit). Criterion 13 compares the UI id/kind set; parentage is
// compared through the API.
// T11: steering end to end. One session on fixture/public: Overview, then first (pointer hold),
// second-a (keyboard Deeper) and second-b (keyboard Custom...). Also success criteria 6 and 13.
import type { BrowserContext, Page } from '@playwright/test'
import { expect, signIn, test } from './fixtures.ts'

interface Node {
  id: string
  step_id: string | null
  parent_id: string | null
  kind: string
  created_at: string
}
interface Detail {
  nodes: Node[]
  steps: { id: string; status: string; parent_node_id: string | null }[]
}
interface Seen {
  id: string
  kind: string
  t: number
}
declare global {
  interface Window {
    __seen?: Seen[]
  }
}

const consoleErrors: string[] = []
const consoleAll: string[] = []

async function detail(page: Page, id: string): Promise<Detail> {
  const res = await page.request.get(`/api/sessions/${id}`)
  expect(res.status()).toBe(200)
  return (await res.json()) as Detail
}

const waypoints = (d: Detail): Node[] => d.nodes.filter((n) => n.kind === 'waypoint')
const triple = (d: Detail): string[] =>
  d.nodes.map((n) => `${n.id}|${n.parent_id ?? ''}|${n.kind}`).sort()

async function openNodes(page: Page) {
  const list = page.getByRole('list', { name: 'Graph nodes' })
  if (!(await list.isVisible())) await page.getByText(/^Nodes \(/).click()
  return list
}

/** Records the time each node row first enters the "Graph nodes" list (by data-node-id). */
async function installRecorder(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const seen = new WeakSet<Element>()
    window.__seen = []
    const scan = (root: Element): void => {
      const rows = root.matches('li[data-kind]')
        ? [root]
        : [...root.querySelectorAll('li[data-kind]')]
      for (const li of rows) {
        if (seen.has(li) || !li.closest('ul[aria-label="Graph nodes"]')) continue
        seen.add(li)
        window.__seen!.push({
          id: li.getAttribute('data-node-id') ?? '',
          kind: li.getAttribute('data-kind') ?? '',
          t: Date.now(),
        })
      }
    }
    new MutationObserver((muts) => {
      for (const m of muts) for (const n of m.addedNodes) if (n instanceof Element) scan(n)
    }).observe(document, { childList: true, subtree: true })
  })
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

/** Open the wheel on the k-th waypoint row with Space, move to `label` with arrows, press Enter. */
async function steerByKeyboard(page: Page, k: number, label: string, text?: string): Promise<void> {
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

/** Hold >= 350 ms on the (only) steerable node, drag to the wedge's drawn box, release. */
async function steerByPointer(page: Page, nodeId: string, label: string): Promise<void> {
  // Collapse the node list (it overlaps the canvas) and refit so every node is on screen.
  if (await page.getByRole('list', { name: 'Graph nodes' }).isVisible())
    await page.getByText(/^Nodes \(/).click()
  await page.getByRole('button', { name: 'Fit chart to view' }).click()
  const readPos = (): Promise<{ x: number; y: number } | null | undefined> =>
    page.evaluate((id) => {
      const f = (
        window as unknown as { __ahoyNodePos?: (id: string) => { x: number; y: number } | null }
      ).__ahoyNodePos
      return f ? f(id) : undefined
    }, nodeId)
  // The fit animates: wait until two reads 100 ms apart agree.
  let pos = await readPos()
  await expect
    .poll(
      async () => {
        const next = await readPos()
        const same = JSON.stringify(next) === JSON.stringify(pos)
        pos = next
        await page.waitForTimeout(100)
        return same && next != null
      },
      { timeout: 5000 },
    )
    .toBe(true)
  expect(pos, `__ahoyNodePos(${nodeId}) on screen`).toBeTruthy()
  await page.mouse.move(pos!.x, pos!.y)
  await page.mouse.down()
  const menu = page.getByRole('menu', { name: /^Steering wheel for/ })
  await page.waitForTimeout(400)
  await expect(menu).toBeVisible()
  const box = await page
    .getByRole('menuitem', { name: label })
    .locator('path.wheel-wedge')
    .boundingBox()
  expect(box, `${label} wedge box`).not.toBeNull()
  await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2, { steps: 12 })
  await page.mouse.up()
  await expect(menu).toHaveCount(0)
}

test.describe.serial('Phase 4: branching by steering', () => {
  let sessionId = ''
  let page: Page
  let ctx: BrowserContext
  let before: Detail
  const stepParents: Record<string, string> = {}

  test.beforeAll(async ({ browser }) => {
    ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    page = await ctx.newPage()
    page.on('console', (m) => {
      consoleAll.push(`[${m.type()}] ${m.text()}`)
      if (m.type() === 'error') consoleErrors.push(`console: ${m.text()}`)
    })
    page.on('pageerror', (e) => consoleErrors.push(`pageerror: ${e.message}`))
    await installRecorder(page)
  })
  test.afterAll(async () => {
    await ctx.close()
    console.log(
      consoleErrors.length
        ? 'CONSOLE ERRORS:\n' + consoleErrors.join('\n')
        : 'CONSOLE ERRORS: none',
    )
  })

  /** One steer: exactly one new step, one new child of the steered waypoint, tool then waypoint. */
  async function expectOneChild(
    parentIdx: number,
    stepsBefore: number,
    label: string,
  ): Promise<Detail> {
    const d0 = before
    const parent = waypoints(d0)[parentIdx]!
    const d1 = await settled(page, sessionId, stepsBefore + 1)
    const fresh = d1.steps.filter((s) => !d0.steps.some((o) => o.id === s.id))
    expect(fresh, `${label}: exactly one new step`).toHaveLength(1)
    expect(fresh[0]!.parent_node_id, `${label}: step parent`).toBe(parent.id)
    const added = d1.nodes.filter((n) => !d0.nodes.some((o) => o.id === n.id))
    expect(
      added.map((n) => n.kind),
      `${label}: new nodes`,
    ).toEqual(['tool', 'waypoint'])
    const kids = (d: Detail) => d.nodes.filter((n) => n.parent_id === parent.id).length
    expect(kids(d1) - kids(d0), `${label}: one new child of the steered node`).toBe(1)
    const wp = added.find((n) => n.kind === 'waypoint')!
    expect(wp.step_id).toBe(fresh[0]!.id)
    stepParents[label] = parent.id
    before = d1
    const list = await openNodes(page)
    await expect(list.locator('li')).toHaveCount(d1.nodes.length)
    await expect(page.getByText(new RegExp(`^Nodes \\(${d1.nodes.length}\\)`))).toBeVisible()
    return d1
  }

  test('1 Overview', async () => {
    await signIn(page, 'alice')
    await page.goto('/')
    await page.getByRole('button', { name: 'New session' }).click()
    const picker = page.getByRole('dialog', { name: 'New session' })
    await picker.getByLabel('Search repositories').fill('public')
    await picker.getByRole('button', { name: /fixture\/public/ }).click()
    await picker.getByRole('button', { name: 'Open repo' }).click()
    await expect(page).toHaveURL(/\/s\/[^/]+$/)
    sessionId = page.url().split('/s/')[1]!
    const nodes = await openNodes(page)
    await expect(nodes.getByText('Mock answer')).toBeAttached({ timeout: 30_000 })
    before = await settled(page, sessionId, 1)
    expect(before.nodes.map((n) => n.kind)).toEqual(['root', 'tool', 'waypoint'])
    await expect(page.locator('.graph-canvas canvas').first()).toBeAttached()
  })

  test('2 first: pointer hold on Overview, Deeper', async () => {
    await steerByPointer(page, waypoints(before)[0]!.id, 'Deeper')
    await expectOneChild(0, 1, 'first')
  })

  test('3 second-a: keyboard Deeper from first', async () => {
    await steerByKeyboard(page, 1, 'Deeper')
    await expectOneChild(1, 2, 'second-a')
  })

  test('4 second-b: keyboard Custom from first', async () => {
    await steerByKeyboard(page, 1, 'Custom…', 'second-b')
    const d = await expectOneChild(1, 3, 'second-b')
    expect(stepParents['second-a']).toBe(stepParents['second-b'])
    const wps = waypoints(d)
    expect(wps).toHaveLength(4)
    // second-a and second-b are siblings under first: both steps hang off the same node
    expect(d.steps.filter((s) => s.parent_node_id === wps[1]!.id)).toHaveLength(2)
  })

  test('5 Success criterion 6: route dot within 1 s of tool_done', async () => {
    const d = await detail(page, sessionId)
    const seen = new Map<string, number>()
    for (const r of await page.evaluate(() => window.__seen ?? []))
      if (!seen.has(r.id)) seen.set(r.id, r.t)
    const tools = d.nodes.filter((n) => n.kind === 'tool')
    expect(tools).toHaveLength(4)
    const missing = tools.filter((n) => !seen.has(n.id)).map((n) => n.id)
    expect(missing, 'tool nodes never seen in the list').toEqual([])
    const deltas = tools.map((n) => seen.get(n.id)! - Date.parse(n.created_at))
    console.log(
      `tool-dot deltas ms (browser first-seen minus created_at): ${deltas.join(', ')}; max ${Math.max(...deltas)}`,
    )
    for (const dt of deltas) {
      expect(dt).toBeLessThanOrEqual(1000)
      expect(dt, 'clock sanity').toBeGreaterThan(-1000)
    }
  })

  test('6 Success criterion 13: identical tree after reload, restart, second context', async ({
    backend,
    browser,
  }) => {
    const apiTree = triple(before)
    expect(apiTree).toHaveLength(9)
    const parentOf = new Map(before.nodes.map((n) => [n.id, n.parent_id ?? '']))
    // UI side: ids from data-node-id, kind from data-kind, parent from the API for that id.
    const uiTree = async (p: Page): Promise<string[]> => {
      const list = await openNodes(p)
      await expect(p.getByText(/^Nodes \(9\)/)).toBeVisible({ timeout: 30_000 })
      const rows = await list.locator('li[data-node-id]').evaluateAll((els) =>
        els.map((e) => ({
          id: e.getAttribute('data-node-id')!,
          kind: e.getAttribute('data-kind')!,
        })),
      )
      expect(new Set(rows.map((r) => r.id)), 'UI id set equals API id set').toEqual(
        new Set(before.nodes.map((n) => n.id)),
      )
      return rows.map((r) => `${r.id}|${parentOf.get(r.id) ?? 'UNKNOWN'}|${r.kind}`).sort()
    }
    const uiKinds = uiTree
    const t0 = await uiKinds(page)
    expect(t0).toEqual(apiTree)

    await page.reload()
    expect(await uiKinds(page)).toEqual(t0)
    expect(triple(await detail(page, sessionId))).toEqual(apiTree)

    await backend.restart()
    await page.reload()
    expect(await uiKinds(page)).toEqual(t0)
    expect(triple(await detail(page, sessionId))).toEqual(apiTree)

    const ctx2 = await browser.newContext()
    try {
      const p2 = await ctx2.newPage()
      await signIn(p2, 'alice')
      await p2.goto(`/s/${sessionId}`)
      expect(await uiKinds(p2)).toEqual(t0)
      expect(triple(await detail(p2, sessionId))).toEqual(apiTree)
    } finally {
      await ctx2.close()
    }
  })

  test('7 No console errors', () => {
    expect(
      consoleErrors,
      `console errors; all console messages:\n${consoleAll.join('\n')}`,
    ).toEqual([])
  })
})
