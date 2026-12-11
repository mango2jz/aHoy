// Phase 6 account deletion (D2, D3). D1 (revoked-access session list) needs a backend test hook
// to revoke mock GitHub access from a test; none exists, so it is not covered here.
import { expect, signIn, test } from './fixtures.ts'

test.describe.serial('Phase 6: account deletion', () => {
  test('D2 + D3 delete my account', async ({ page }) => {
    await signIn(page, 'mallory')
    const login = ((await (await page.request.get('/api/me')).json()) as { login: string }).login
    await page.goto('/settings')
    await page.getByRole('heading', { name: 'Delete my account' }).scrollIntoViewIfNeeded()
    const input = page.getByLabel(`Type ${login} to confirm`, { exact: true })
    const btn = page.getByRole('button', { name: 'Delete account' })
    await expect(btn).toBeDisabled()
    await input.fill('not-' + login)
    await expect(btn).toBeDisabled()

    // D3
    await input.fill(login)
    await expect(btn).toBeEnabled()
    await btn.click()
    await expect(page).toHaveURL(/\/signin$/)
    expect((await page.request.get('/api/me')).status()).toBe(401)
    await page.screenshot({ path: 'e2e-evidence/d3-signin.png' })

    await signIn(page, 'mallory')
    const sessions = await page.request.get('/api/sessions')
    expect(sessions.status()).toBe(200)
    expect(await sessions.json()).toEqual([])
  })
})
