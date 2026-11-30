import { expect, signIn, test } from './fixtures.ts'

test('alice signs in and sees her login and avatar initial', async ({ page }) => {
  await signIn(page, 'alice')

  const me = await page.request.get('/api/me')
  expect(me.ok()).toBe(true)
  expect(await me.json()).toMatchObject({ login: 'alice' })

  await page.goto('/')
  const menu = page.locator('.avatar-menu')
  await expect(menu.locator('.avatar')).toHaveText('A')
  await expect(menu).toContainText('alice')
})
