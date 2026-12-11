import { expect, openOverview, signIn, test } from './fixtures.ts'

test('sign in, create a private-repo session, see Overview, sign out', async ({ page }) => {
  // 1. Signed out: / ends on /signin.
  await page.goto('/')
  await expect(page).toHaveURL(/\/signin$/)
  await expect(page.getByRole('button', { name: 'Sign in with GitHub' })).toBeVisible()
  await expect(page.getByText('sends context to Google Gemini', { exact: false })).toBeVisible()

  // 2. Mock sign-in, then home.
  await signIn(page, 'alice')
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Sessions' })).toBeVisible()

  // 3. New session -> pick fixture/demo -> private notice -> session page.
  await page.getByRole('button', { name: 'New session' }).click()
  const picker = page.getByRole('dialog', { name: 'New session' })
  await picker.getByLabel('Search repositories').fill('demo')
  await picker.getByRole('button', { name: /fixture\/demo/ }).click()
  await picker.getByRole('button', { name: 'Open repo' }).click()
  const notice = page.getByRole('dialog', { name: 'Private repository' })
  await notice.getByRole('button', { name: 'I understand' }).click()
  await expect(page).toHaveURL(/\/s\/[^/]+$/)

  // 4. Intake completes, then the E2E seed supplies the Overview waypoint.
  const sessionId = page.url().split('/s/')[1]!
  await openOverview(page, sessionId)
  await page.getByText(/^Nodes \(/).click()
  const nodes = page.getByRole('list', { name: 'Graph nodes' })
  await expect(nodes.getByText('Mock answer')).toBeAttached({ timeout: 30_000 })
  await expect(nodes.locator('li[data-kind="tool"]')).toHaveCount(0)
  await expect(nodes.locator('li[data-kind="intake"]')).toHaveCount(1)

  // 5. Sign out.
  await page.goto('/')
  await page.locator('.avatar-menu button[aria-haspopup="menu"]').click()
  await page.getByRole('menuitem', { name: 'Sign out' }).click()
  await expect(page).toHaveURL(/\/signin$/)
  expect((await page.request.get('/api/me')).status()).toBe(401)

  // 6. Sign in again: the session is listed.
  await signIn(page, 'alice')
  await page.goto('/')
  await expect(page.getByRole('button', { name: /fixture\/demo/ })).toBeVisible()
})
