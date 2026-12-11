import {
  test as base,
  expect,
  type APIResponse,
  type BrowserContext,
  type Page,
} from '@playwright/test'
import { crashBackend, restartBackend, startBackend } from './backend.ts'
import { headerText, record, recordJar, recordSetCookies } from './scan.ts'

export type MockUser = 'alice' | 'bob' | 'mallory' | 'carol' | 'dave' | 'erin'

/** Sign in through the mock login route; the session cookie lands in the page's context. */
export async function signIn(
  page: Page,
  user: MockUser,
  provider: 'github' | 'google' = 'github',
): Promise<void> {
  const res = await page.request.get(`/auth/mock/login?user=${user}&provider=${provider}`)
  expect(res.ok(), `mock login for ${user}`).toBe(true)
}

/** Wait for the Intake node, submit it (Skip, or Start with `marks`), return the Overview waypoint. */
export async function openOverview(
  page: Page,
  sessionId = new URL(page.url()).pathname.split('/s/')[1]!,
  how: 'skip' | 'start' = 'skip',
): Promise<string> {
  if (new URL(page.url()).pathname !== `/s/${sessionId}`) await page.goto(`/s/${sessionId}`)
  const nodes = page.getByRole('list', { name: 'Graph nodes', includeHidden: true })
  await expect(nodes.locator('li[data-kind="intake"]')).toBeAttached({ timeout: 30_000 })
  const intake = page.getByRole('region', { name: 'Intake' })
  await expect(intake).toBeVisible({ timeout: 30_000 })
  await expect(intake.getByRole('button', { name: 'Start' })).toBeEnabled({ timeout: 30_000 })
  await intake.getByRole('button', { name: how === 'skip' ? 'Skip' : 'Start' }).click()
  const waypoint = nodes.locator('li[data-kind="waypoint"]').first()
  await expect(waypoint.getByText('Mock answer')).toBeAttached({ timeout: 30_000 })
  const id = await waypoint.getAttribute('data-node-id')
  expect(id, 'Overview waypoint id').not.toBeNull()
  return id!
}

/**
 * Hold the pointer on a graph node until its steering wheel opens; the button stays down.
 * Finish with `releaseOn` (a wedge or outer-ring item) or `page.mouse.up()` on empty canvas.
 */
export async function holdOnNode(page: Page, nodeId: string): Promise<void> {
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
  await page.waitForTimeout(400)
  await expect(page.getByRole('menu', { name: /^Steering wheel for/ })).toBeVisible()
}

/** Move the held pointer onto the centre of a wheel item (first ring or outer ring). */
export async function hoverWheelItem(page: Page, label: string): Promise<void> {
  const item = page.getByRole('menuitem', { name: label })
  const shape = item.locator('path').first()
  const box = await shape.boundingBox()
  expect(box, `${label} item box`).not.toBeNull()
  await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2, { steps: 12 })
}

export interface BackendControl {
  /** Kill the managed backend and start it again, waiting for /api/health. */
  restart(): Promise<void>
  /** SIGKILL the owned process group, then start it again and wait for recovery. */
  crashAndRestart(): Promise<void>
}

// --- T30 recording: every spec's API bodies, SSE payloads and cookies go to SCAN_DIR ---------

function isApi(url: string): boolean {
  const path = new URL(url).pathname
  return path.startsWith('/api/') || path.startsWith('/auth/')
}

async function recordApiResponse(res: APIResponse, method: string): Promise<void> {
  if (!isApi(res.url())) return
  recordSetCookies(res.headersArray(), res.url())
  const body = await res.body().catch(() => null)
  if (body === null) return
  const sse = (res.headers()['content-type'] ?? '').includes('text/event-stream')
  // Tagged `request`: the scan counts untagged `<METHOD> http://…` records as browser bodies.
  record(sse ? 'sse.log' : 'api-bodies.log', `request ${method} ${res.url()} ${res.status()}`, body)
}

const REQUEST_METHODS = ['get', 'post', 'put', 'patch', 'delete', 'head', 'fetch'] as const
type RequestFn = (...args: unknown[]) => Promise<APIResponse>

async function recordPage(context: BrowserContext, page: Page): Promise<void> {
  // SSE payloads as the browser received them (Chromium's DevTools protocol).
  try {
    const cdp = await context.newCDPSession(page)
    cdp.on('Network.eventSourceMessageReceived', (e) => {
      record('sse.log', `sse ${e.eventName} ${e.eventId}`, e.data)
    })
    await cdp.send('Network.enable')
  } catch {
    // page closed before we got to it
  }
}

const recorded = new WeakSet<BrowserContext>()

/** Record every API response, Set-Cookie and SSE message seen in a browser context. */
export function recordContext(context: BrowserContext): void {
  if (recorded.has(context)) return
  recorded.add(context)
  context.on('response', (res) => {
    if (!isApi(res.url())) return
    void (async () => {
      const headers = await res.headersArray()
      recordSetCookies(headers, res.url())
      recordJar(await context.cookies())
      const head = `${res.request().method()} ${res.url()} ${res.status()}`
      if (res.status() >= 300 && res.status() < 400) {
        // A redirect has no body: its status and headers (Location) are what it says.
        record('api-bodies.log', head, headerText(headers))
        return
      }
      // A live SSE body never finishes; its messages are recorded per event instead.
      if ((res.headers()['content-type'] ?? '').includes('text/event-stream')) return
      record('api-bodies.log', head, await res.body())
    })().catch(() => {}) // redirects have no body; closed pages drop theirs
  })
  // page.request is context.request: its responses never reach the 'response' event.
  const request = context.request as unknown as Record<(typeof REQUEST_METHODS)[number], RequestFn>
  for (const method of REQUEST_METHODS) {
    const original = request[method].bind(context.request)
    request[method] = async (...args: unknown[]) => {
      const res = await original(...args)
      await recordApiResponse(res, method.toUpperCase())
      recordJar(await context.cookies().catch(() => []))
      return res
    }
  }
  for (const page of context.pages()) void recordPage(context, page)
  context.on('page', (page) => void recordPage(context, page))
}

export const test = base.extend<object, { backend: BackendControl }>({
  backend: [
    // Playwright requires the destructured first argument.
    // eslint-disable-next-line no-empty-pattern
    async ({}, use) => {
      await use({
        restart: restartBackend,
        crashAndRestart: async () => {
          await crashBackend()
          await startBackend()
        },
      })
    },
    { scope: 'worker' },
  ],
  // Specs that open their own contexts (browser.newContext) are recorded too.
  browser: [
    async ({ browser }, provide) => {
      const newContext = browser.newContext.bind(browser)
      browser.newContext = async (...args) => {
        const context = await newContext(...args)
        recordContext(context)
        return context
      }
      await provide(browser)
    },
    { scope: 'worker' },
  ],
  context: async ({ context }, provide) => {
    recordContext(context)
    await provide(context)
  },
})

export { expect }
