import { APP_ORIGIN } from './env.ts'
import { expect, openOverview, signIn, test } from './fixtures.ts'

test('Overview and tool calls appear in the waypoint panel', async ({ page }) => {
  await signIn(page, 'alice')

  const created = await page.request.post('/api/sessions', {
    headers: { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' },
    data: { repo_id: 7002 }, // fixture/public (mock GitHub)
  })
  expect(created.ok(), await created.text()).toBe(true)
  const { id } = (await created.json()) as { id: string }

  const parent = await openOverview(page, id)
  const admitted = await page.request.post(`/api/sessions/${id}/steer`, {
    headers: { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' },
    data: { parent_id: parent, wedge: 'custom', instruction: 'show route calls' },
  })
  expect(admitted.status(), await admitted.text()).toBe(201)
  const { step_id: stepId } = (await admitted.json()) as { step_id: string }
  await expect
    .poll(async () => {
      const detail = (await (await page.request.get(`/api/sessions/${id}`)).json()) as {
        steps: { id: string; status: string }[]
      }
      return detail.steps.find((step) => step.id === stepId)?.status
    })
    .toBe('done')
  const detail = (await (await page.request.get(`/api/sessions/${id}`)).json()) as {
    nodes: { id: string; kind: string; step_id: string | null; tool?: { name: string } | null }[]
  }
  const waypoint = detail.nodes.find((n) => n.kind === 'waypoint' && n.step_id === stepId)!
  const call = detail.nodes.find((n) => n.kind === 'tool' && n.step_id === stepId)
  expect(call?.tool?.name).toBe('list_dir')
  await page.getByText(/^Nodes \(/).click()
  const nodes = page.getByRole('list', { name: 'Graph nodes' })
  const item = nodes.locator(`li[data-node-id="${waypoint.id}"] button`)
  await expect(item).toHaveText('Mock answer', { timeout: 30_000 })
  await expect(nodes.locator('li[data-kind="tool"]')).toHaveCount(0)
  await expect(page.locator('.graph-canvas canvas').first()).toBeAttached()

  await item.click()
  const side = page.getByRole('complementary', { name: 'Selected node' })
  await expect(side.getByRole('heading', { name: 'Mock answer' })).toBeVisible()
  await expect(side.getByText('This answer comes from the mock provider.')).toBeVisible()
  await side.locator('.route-list li').filter({ hasText: 'list_dir' }).getByRole('button').click()
  await expect(side.getByRole('heading', { name: 'list_dir' })).toBeVisible()
  await expect(nodes.locator(`li[data-node-id="${call!.id}"]`)).toHaveCount(0)
})
