/// <reference lib="dom" />
/// <reference lib="dom.iterable" />
// Criterion 6 measures the pending class on the steered Cytoscape node. Criterion 13 checks the
// complete API tree and the knowledge-only Cytoscape projection independently.
// T11: steering end to end. One session on fixture/public: Overview, then first (pointer hold),
// second-a (keyboard Deeper) and second-b (keyboard Custom...). Also success criteria 6 and 13.
import type { BrowserContext, Page } from '@playwright/test'
import { expect, openOverview, signIn, test } from './fixtures.ts'

interface Node {
  id: string
  step_id: string | null
  parent_id: string | null
  kind: string
}
interface Detail {
  nodes: Node[]
  steps: { id: string; status: string; parent_node_id: string | null }[]
}
interface CanvasElement {
  id(): string
  data(name: string): string | null
  source(): CanvasElement
  target(): CanvasElement
  hasClass(name: string): boolean
  empty(): boolean
  on(event: 'class', listener: () => void): void
  off(event: 'class', listener: () => void): void
}
interface CanvasCollection {
  map<T>(fn: (element: CanvasElement) => T): T[]
}
interface CytoscapeCore {
  nodes(): CanvasCollection
  edges(): CanvasCollection
  getElementById(id: string): CanvasElement
}
interface CanvasHost extends HTMLElement {
  _cyreg?: { cy?: CytoscapeCore }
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

function projectedTree(nodes: Node[]): { nodes: string[]; edges: string[] } {
  const drawn = new Set(
    nodes.filter((n) => ['root', 'intake', 'waypoint'].includes(n.kind)).map((n) => n.id),
  )
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const projected = nodes
    .filter((n) => drawn.has(n.id))
    .map((n) => {
      let parent = n.parent_id
      while (parent && !drawn.has(parent)) parent = byId.get(parent)?.parent_id ?? null
      return { id: n.id, kind: n.kind, parent }
    })
  return {
    nodes: projected.map((n) => `${n.id}|${n.parent ?? ''}|${n.kind}`).sort(),
    edges: projected
      .filter((n) => n.parent)
      .map((n) => `${n.parent}|${n.id}`)
      .sort(),
  }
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

/** Open the waypoint's wheel with Space, move to `label` with arrows, press Enter. */
async function steerByKeyboard(
  page: Page,
  parentId: string,
  label: string,
  text?: string,
): Promise<number> {
  const list = await openNodes(page)
  await list.locator(`li[data-kind="waypoint"][data-node-id="${parentId}"] button`).focus()
  await page.keyboard.press('Space')
  await expect(page.getByRole('menu', { name: /^Steering wheel for/ })).toBeVisible()
  for (let i = 0; i < 9; i++) {
    const cur = await page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? '')
    if (cur === label) break
    await page.keyboard.press('ArrowRight')
  }
  await expect(page.getByRole('menuitem', { name: label })).toBeFocused()
  const submit = async (): Promise<number> => {
    const response = page.waitForResponse(
      (res) => res.url().endsWith('/steer') && res.request().method() === 'POST',
    )
    await page.keyboard.press('Enter')
    const res = await response
    expect(res.status()).toBe(201)
    const { startTime, responseStart } = res.request().timing()
    expect(responseStart).toBeGreaterThanOrEqual(0)
    return startTime + responseStart
  }
  let admittedAt: number
  if (text !== undefined) {
    await page.keyboard.press('Enter')
    await page.getByLabel('Your instruction').fill(text)
    admittedAt = await submit()
  } else {
    admittedAt = await submit()
  }
  await expect(page.getByRole('menu')).toHaveCount(0)
  return admittedAt
}

async function canvasTree(page: Page): Promise<{ nodes: string[]; edges: string[] }> {
  return page.locator('.graph-canvas').evaluate((host) => {
    const cy = (host as CanvasHost)._cyreg?.cy
    if (!cy) throw new Error('Cytoscape instance is unavailable')
    return {
      nodes: cy
        .nodes()
        .map((node) => `${node.id()}|${node.data('parentId') ?? ''}|${node.data('kind')}`)
        .sort(),
      edges: cy
        .edges()
        .map((edge) => `${edge.source().id()}|${edge.target().id()}`)
        .sort(),
    }
  })
}

async function steerAndMeasurePending(
  page: Page,
  parentId: string,
  label: string,
  text?: string,
): Promise<number> {
  const capture = await page.locator('.graph-canvas').evaluateHandle((host, id) => {
    const node = (host as CanvasHost)._cyreg?.cy?.getElementById(id)
    if (!node || node.empty()) throw new Error(`No Cytoscape parent ${id}`)
    if (node.hasClass('queued') || node.hasClass('pulse'))
      throw new Error(`Parent ${id} is pending`)

    // Canvas nodes have no DOM element. Mirror the first pending class to a test-only element.
    const marker = document.createElement('span')
    let at = 0
    const onClass = () => {
      const pending = node.hasClass('queued') ? 'queued' : node.hasClass('pulse') ? 'pulse' : ''
      if (!pending || at) return
      at = performance.timeOrigin + performance.now()
      marker.className = pending
    }
    const state = { firstSeenAt: 0, stop }
    const observer = new MutationObserver(() => {
      state.firstSeenAt = at
      stop()
    })
    function stop() {
      observer.disconnect()
      node!.off('class', onClass)
    }
    observer.observe(marker, { attributes: true, attributeFilter: ['class'] })
    node.on('class', onClass)
    return state
  }, parentId)

  try {
    const admittedAt = await steerByKeyboard(page, parentId, label, text)
    const observed = await page.waitForFunction((state) => state.firstSeenAt, capture, {
      timeout: 1000,
    })
    const elapsed = (await observed.jsonValue()) - admittedAt
    await observed.dispose()
    expect(elapsed, `pending mark on ${parentId} after admission`).toBeGreaterThanOrEqual(0)
    expect(elapsed, `pending mark on ${parentId} within 1 s`).toBeLessThanOrEqual(1000)
    return elapsed
  } finally {
    await capture.evaluate((state) => state.stop())
    await capture.dispose()
  }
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
  let pendingMark: { parentId: string; elapsed: number } | undefined
  const stepParents: Record<string, string> = {}

  test.beforeAll(async ({ browser }) => {
    ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    page = await ctx.newPage()
    page.on('console', (m) => {
      consoleAll.push(`[${m.type()}] ${m.text()}`)
      if (m.type() === 'error') consoleErrors.push(`console: ${m.text()}`)
    })
    page.on('pageerror', (e) => consoleErrors.push(`pageerror: ${e.message}`))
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
    const drawnCount = d1.nodes.filter((n) =>
      ['root', 'intake', 'waypoint'].includes(n.kind),
    ).length
    const list = await openNodes(page)
    await expect(list.locator('li')).toHaveCount(drawnCount)
    await expect(page.getByText(new RegExp(`^Nodes \\(${drawnCount}\\)`))).toBeVisible()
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
    await openOverview(page)
    before = await settled(page, sessionId, 2)
    expect(before.nodes.map((n) => n.kind)).toEqual(['root', 'tool', 'intake', 'tool', 'waypoint'])
    await expect(page.locator('.graph-canvas canvas').first()).toBeAttached()
  })

  test('2 first: pointer hold on Overview, Deeper', async () => {
    await steerByPointer(page, waypoints(before)[0]!.id, 'Deeper')
    await expectOneChild(0, 2, 'first')
  })

  test('3 second-a: keyboard Deeper from first', async () => {
    const parentId = waypoints(before)[1]!.id
    const elapsed = await steerAndMeasurePending(page, parentId, 'Deeper')
    pendingMark = { parentId, elapsed }
    await expectOneChild(1, 3, 'second-a')
  })

  test('4 second-b: keyboard Custom from first', async () => {
    await steerAndMeasurePending(page, waypoints(before)[1]!.id, 'Custom…', 'second-b')
    const d = await expectOneChild(1, 4, 'second-b')
    expect(stepParents['second-a']).toBe(stepParents['second-b'])
    const wps = waypoints(d)
    expect(wps).toHaveLength(4)
    // second-a and second-b are siblings under first: both steps hang off the same node
    expect(d.steps.filter((s) => s.parent_node_id === wps[1]!.id)).toHaveLength(2)
  })

  test('5 Success criterion 6: pending mark on parent within 1 s of admission', async () => {
    expect(pendingMark?.parentId).toBe(waypoints(before)[1]!.id)
    const elapsed = pendingMark!.elapsed
    console.log(
      `pending mark on ${pendingMark!.parentId} appeared ${elapsed.toFixed(1)} ms after admission`,
    )
    expect(elapsed).toBeGreaterThanOrEqual(0)
    expect(elapsed).toBeLessThanOrEqual(1000)
  })

  test('6 Success criterion 13: identical tree after reload, restart, second context', async ({
    backend,
    browser,
  }) => {
    const apiTree = triple(before)
    expect(apiTree).toHaveLength(11)
    expect(before.nodes.map((n) => n.kind).sort()).toEqual(
      ['root', 'intake', ...Array(4).fill('waypoint'), ...Array(5).fill('tool')].sort(),
    )
    const projected = projectedTree(before.nodes)
    const uiTree = async (p: Page): Promise<{ nodes: string[]; edges: string[] }> => {
      const list = await openNodes(p)
      await expect(p.getByText(/^Nodes \(6\)/)).toBeVisible({ timeout: 30_000 })
      const rows = await list
        .locator('li[data-node-id]')
        .evaluateAll((els) =>
          els.map((e) => `${e.getAttribute('data-node-id')}|${e.getAttribute('data-kind')}`).sort(),
        )
      expect(rows).toEqual(
        before.nodes
          .filter((n) => ['root', 'intake', 'waypoint'].includes(n.kind))
          .map((n) => `${n.id}|${n.kind}`)
          .sort(),
      )
      const canvas = await canvasTree(p)
      expect(canvas.nodes).toEqual(projected.nodes)
      expect(canvas.edges).toEqual(projected.edges)
      return canvas
    }
    const t0 = await uiTree(page)

    await page.reload()
    expect(await uiTree(page)).toEqual(t0)
    expect(triple(await detail(page, sessionId))).toEqual(apiTree)

    await backend.restart()
    await page.reload()
    expect(await uiTree(page)).toEqual(t0)
    expect(triple(await detail(page, sessionId))).toEqual(apiTree)

    const ctx2 = await browser.newContext()
    try {
      const p2 = await ctx2.newPage()
      await signIn(p2, 'alice')
      await p2.goto(`/s/${sessionId}`)
      expect(await uiTree(p2)).toEqual(t0)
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
