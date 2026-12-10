/// <reference lib="dom" />
import type { Page } from '@playwright/test'
import type { Core } from 'cytoscape'
import type { components } from '../src/api/schema.d.ts'
import { APP_ORIGIN } from './env.ts'
import { expect, openOverview, signIn, test } from './fixtures.ts'

type Detail = {
  nodes: components['schemas']['GraphNode'][]
  steps: components['schemas']['StepOut'][]
}
const reason = 'The model gave an invalid answer twice.'
const headers = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' }

test.use({ viewport: { width: 1440, height: 900 } })

function graphNodes(page: Page) {
  return page.getByRole('list', { name: 'Graph nodes' })
}

function failureNotice(page: Page) {
  return page
    .getByRole('complementary', { name: 'Selected node' })
    .getByRole('group', { name: 'Step failed' })
}

async function selectParent(page: Page, parentId: string): Promise<void> {
  const nodes = graphNodes(page)
  if (!(await nodes.isVisible())) await page.getByText(/^Nodes \(/).click()
  await nodes.locator(`li[data-node-id="${parentId}"] button`).click()
  await expect(
    page
      .getByRole('complementary', { name: 'Selected node' })
      .getByRole('heading', { name: 'Mock answer' }),
  ).toBeVisible()
}

async function detail(page: Page, sessionId: string): Promise<Detail> {
  const res = await page.request.get(`/api/sessions/${sessionId}`)
  expect(res.status()).toBe(200)
  return (await res.json()) as Detail
}

async function steer(
  page: Page,
  sessionId: string,
  parentId: string,
  instruction: string,
): Promise<string> {
  const res = await page.request.post(`/api/sessions/${sessionId}/steer`, {
    headers,
    data: { parent_id: parentId, wedge: 'custom', instruction },
  })
  expect(res.status(), await res.text()).toBe(201)
  return ((await res.json()) as { step_id: string }).step_id
}

async function setup(page: Page) {
  await signIn(page, 'alice')
  const res = await page.request.post('/api/sessions', { headers, data: { repo_id: 7002 } })
  expect(res.status(), await res.text()).toBe(201)
  const { id: sessionId } = (await res.json()) as { id: string }
  const parentId = await openOverview(page, sessionId)
  await selectParent(page, parentId)
  return { sessionId, parentId }
}

test('failure is anchored and persists until Retry or Dismiss', async ({ page }) => {
  test.setTimeout(60_000)
  const { sessionId, parentId } = await setup(page)
  const notice = failureNotice(page)
  const caption = page
    .locator(`.hold-ring-layer g[data-node-id="${parentId}"]`)
    .getByText('1 failed')
  const failedId = await steer(page, sessionId, parentId, '[[mock:fail-once]] First failure')
  await expect(notice.getByText(reason, { exact: true })).toBeVisible()
  await expect(caption).toBeVisible()

  await page.reload()
  await selectParent(page, parentId)
  await expect(notice.getByText(reason, { exact: true })).toBeVisible()
  await expect(caption).toBeVisible()
  const failed = await detail(page, sessionId)
  expect(failed.nodes).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ kind: 'tool' }),
      expect.objectContaining({ kind: 'error', step_id: failedId }),
    ]),
  )
  const canvas = page.locator('.graph-canvas')
  await expect
    .poll(() =>
      canvas.evaluate((host) => {
        const cy = (host as Element & { _cyreg?: { cy: Core } })._cyreg?.cy
        return cy
          ?.nodes()
          .map((node) => node.data('kind') as string)
          .sort()
      }),
    )
    .toEqual(['intake', 'root', 'waypoint'])
  await page.getByRole('button', { name: 'Fit chart to view' }).click()
  await page.screenshot({ path: 'e2e-evidence/knowledge-only-canvas.png' })

  const retryResponse = page.waitForResponse(
    (res) =>
      res.request().method() === 'POST' &&
      new URL(res.url()).pathname === `/api/sessions/${sessionId}/steps/${failedId}/retry`,
  )
  await notice.getByRole('button', { name: 'Retry', exact: true }).click()
  const retried = await retryResponse
  expect(retried.status()).toBe(201)
  const { step_id: newStepId } = (await retried.json()) as { step_id: string }
  expect(newStepId).not.toBe(failedId)
  await page.reload()
  await selectParent(page, parentId)
  await expect(notice).toHaveCount(0)
  let newWaypointId: string | undefined
  await expect
    .poll(async () => {
      const d = await detail(page, sessionId)
      newWaypointId = d.nodes.find(
        (node) => node.step_id === newStepId && node.kind === 'waypoint',
      )?.id
      return newWaypointId
    })
    .toBeTruthy()
  await expect(graphNodes(page).locator(`li[data-node-id="${newWaypointId}"]`)).toBeVisible()

  const secondId = await steer(page, sessionId, parentId, '[[mock:fail-once]] Second failure')
  await expect(notice.getByText(reason, { exact: true })).toBeVisible()
  const dismissResponse = page.waitForResponse(
    (res) =>
      res.request().method() === 'POST' &&
      new URL(res.url()).pathname === `/api/sessions/${sessionId}/steps/${secondId}/dismiss`,
  )
  await notice.getByRole('button', { name: 'Dismiss', exact: true }).click()
  expect((await dismissResponse).status()).toBe(204)
  await page.reload()
  await selectParent(page, parentId)
  await expect(notice).toHaveCount(0)
  await expect(caption).toHaveCount(0)
})

test('startup recovers the running step and viewers see its failure without actions', async ({
  page,
  backend,
  browser,
}) => {
  test.setTimeout(60_000)
  const { sessionId, parentId } = await setup(page)
  const stepId = await steer(page, sessionId, parentId, '[[mock:hang]] Interrupt this step')
  const status = async () =>
    (await detail(page, sessionId)).steps.find((step) => step.id === stepId)?.status
  await expect.poll(status).toBe('running')
  await backend.crashAndRestart()
  await expect.poll(status).toBe('interrupted')
  await page.reload()
  await selectParent(page, parentId)
  await expect(failureNotice(page).getByText('interrupted', { exact: true })).toBeVisible()

  const sharing = page.getByRole('switch', { name: 'Shared' })
  await sharing.click()
  await expect(sharing).toHaveAttribute('aria-checked', 'true')
  const viewer = await browser.newContext()
  try {
    const view = await viewer.newPage()
    await signIn(view, 'bob')
    await view.goto(`/s/${sessionId}`)
    await expect(view.getByRole('status').filter({ hasText: 'View only' })).toBeVisible()
    await selectParent(view, parentId)
    const notice = failureNotice(view)
    await expect(notice.getByText('interrupted', { exact: true })).toBeVisible()
    await expect(notice.getByRole('button', { name: 'Retry' })).toHaveCount(0)
    await expect(notice.getByRole('button', { name: 'Dismiss' })).toHaveCount(0)
  } finally {
    await viewer.close()
  }
})
