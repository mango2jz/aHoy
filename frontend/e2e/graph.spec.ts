import { APP_ORIGIN } from './env.ts'
import { expect, signIn, test } from './fixtures.ts'

test('Overview streams into the graph with tool nodes', async ({ page }) => {
  await signIn(page, 'alice')

  const created = await page.request.post('/api/sessions', {
    headers: { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' },
    data: { repo_id: 7002 }, // fixture/public (mock GitHub)
  })
  expect(created.ok(), await created.text()).toBe(true)
  const { id } = (await created.json()) as { id: string }

  await page.goto(`/s/${id}`)
  await page.getByText(/^Nodes \(/).click()
  const nodes = page.getByRole('list', { name: 'Graph nodes' })
  await expect(nodes.getByText('Mock answer')).toBeAttached({ timeout: 30_000 })
  await expect(nodes.locator('li[data-kind="tool"]').first()).toBeAttached()
  await expect(page.locator('.graph-canvas canvas').first()).toBeAttached()

  // Select the waypoint through the accessible node list; the side panel shows it.
  // The mock waypoint has no code_refs, so the code viewer is covered by unit tests only.
  const item = nodes.getByRole('button', { name: 'Mock answer' })
  await item.click()
  const side = page.getByRole('complementary', { name: 'Selected node' })
  await expect(side.getByRole('heading', { name: 'Mock answer' })).toBeVisible()
  await expect(side.getByText('This answer comes from the mock provider.')).toBeVisible()
})
