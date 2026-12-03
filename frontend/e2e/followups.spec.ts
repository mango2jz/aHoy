/// <reference lib="dom" />
// Phase 4 follow-ups: drag a node, the hold ring, and the narrow-window panel sheet.
import type { Page } from '@playwright/test'
import { APP_ORIGIN } from './env.ts'
import { expect, signIn, test } from './fixtures.ts'

async function newSession(page: Page): Promise<string> {
  const created = await page.request.post('/api/sessions', {
    headers: { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' },
    data: { repo_id: 7002 }, // fixture/public (mock GitHub)
  })
  expect(created.ok(), await created.text()).toBe(true)
  return ((await created.json()) as { id: string }).id
}

async function waypointId(page: Page, id: string): Promise<string> {
  let wp: string | undefined
  await expect
    .poll(
      async () => {
        const res = await page.request.get(`/api/sessions/${id}`)
        const d = (await res.json()) as { nodes: { id: string; kind: string }[] }
        wp = d.nodes.find((n) => n.kind === 'waypoint')?.id
        return wp
      },
      { timeout: 30_000 },
    )
    .toBeTruthy()
  return wp!
}

/** The node's client position once the layout and fit have settled. */
async function stablePos(page: Page, nodeId: string): Promise<{ x: number; y: number }> {
  const read = (): Promise<{ x: number; y: number } | null> =>
    page.evaluate(
      (id) =>
        (
          window as unknown as { __ahoyNodePos?: (id: string) => { x: number; y: number } | null }
        ).__ahoyNodePos?.(id) ?? null,
      nodeId,
    )
  let pos = await read()
  await expect
    .poll(
      async () => {
        const next = await read()
        const same = JSON.stringify(next) === JSON.stringify(pos)
        pos = next
        await page.waitForTimeout(100)
        return same && next != null
      },
      { timeout: 5000 },
    )
    .toBe(true)
  return pos!
}

test('drag moves a waypoint without opening the wheel; a hold draws the hold ring', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, 'alice')
  const id = await newSession(page)
  await page.goto(`/s/${id}`)
  const wp = await waypointId(page, id)
  await expect(page.locator('.graph-canvas canvas').first()).toBeAttached()
  await page.getByRole('button', { name: 'Fit chart to view' }).click()
  const start = await stablePos(page, wp)

  // Press: the hold ring appears at once.
  await page.mouse.move(start.x, start.y)
  await page.mouse.down()
  await expect(page.locator('.hold-ring')).toBeAttached()
  // Move 40 px well within 300 ms: the hold is cancelled and the node is dragged.
  await page.mouse.move(start.x + 40, start.y + 20, { steps: 5 })
  await expect(page.locator('.hold-ring')).toHaveCount(0)
  await page.mouse.up()
  await page.waitForTimeout(400)
  await expect(page.getByRole('menu')).toHaveCount(0)
  const end = await stablePos(page, wp)
  expect(Math.abs(end.x - (start.x + 40))).toBeLessThanOrEqual(2)
  expect(Math.abs(end.y - (start.y + 20))).toBeLessThanOrEqual(2)

  // A still hold still opens the wheel, and the ring is gone once it does.
  await page.mouse.move(end.x, end.y)
  await page.mouse.down()
  await page.waitForTimeout(400)
  await expect(page.getByRole('menu', { name: /^Steering wheel for/ })).toBeVisible()
  await expect(page.locator('.hold-ring')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await page.mouse.up()
})

test('narrow window: no sideways scroll; the reading panel is a toggleable sheet', async ({
  page,
}) => {
  await page.setViewportSize({ width: 800, height: 900 })
  await signIn(page, 'alice')
  const id = await newSession(page)
  await page.goto(`/s/${id}`)
  await waypointId(page, id)
  const side = page.getByRole('complementary', { name: 'Selected node' })
  const toggle = page.getByRole('button', { name: /reading panel$/ })
  await expect(toggle).toBeVisible()
  await expect(side).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(800)
  const box = await side.boundingBox()
  expect(box!.x + box!.width).toBeLessThanOrEqual(800)

  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(side).toBeHidden()

  // Selecting a node opens the sheet again; Esc inside it closes it and focuses the toggle.
  await page.getByText(/^Nodes \(/).click()
  await page
    .getByRole('list', { name: 'Graph nodes' })
    .getByRole('button', { name: 'Mock answer' })
    .click()
  await expect(side).toBeVisible()
  await side.locator('.scroll').focus()
  await page.keyboard.press('Escape')
  await expect(side).toBeHidden()
  await expect(toggle).toBeFocused()

  // Back to wide: the toggle goes and the panel is a column again.
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(toggle).toHaveCount(0)
  await expect(side).toBeVisible()
})
