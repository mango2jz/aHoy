import { resolve } from 'node:path'
import { expect, openOverview, signIn, test } from './fixtures.ts'

test('Carol signs in with Google and opens an Upload session through Overview', async ({
  page,
}) => {
  await page.goto('/signin')
  await expect(page.getByRole('button', { name: 'Sign in with Google' })).toBeVisible()
  await signIn(page, 'carol', 'google')
  await page.goto('/')
  await page.getByRole('button', { name: 'New session' }).click()
  const dialog = page.getByRole('dialog', { name: 'New session' })
  await expect(dialog.getByRole('tab', { name: 'Repo' })).toBeDisabled()
  await expect(dialog.getByText('Connect GitHub to open repos')).toBeVisible()
  const link = dialog.getByRole('tab', { name: 'Link' })
  const upload = dialog.getByRole('tab', { name: 'Upload' })
  await expect(link).toHaveAttribute('aria-selected', 'true')
  await expect(link).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(upload).toBeFocused()
  await dialog
    .getByLabel('Drop a PDF or choose a file')
    .setInputFiles(resolve(import.meta.dirname, 'fixtures/paper.pdf'))
  await dialog.getByRole('button', { name: 'Upload PDF' }).click()
  await dialog.getByRole('button', { name: 'I understand' }).click()
  await expect(page).toHaveURL(/\/s\/[^/]+$/)
  await openOverview(page)
})

test('Dave can cancel a pending GitHub link and then confirm a new one', async ({ page }) => {
  await signIn(page, 'dave', 'google')
  await page.goto('/settings?connect=github')
  const connect = page.getByRole('button', { name: 'Connect GitHub' })
  await expect(connect).toBeFocused()

  async function openConfirmation(): Promise<void> {
    const callback = page.waitForResponse(
      (response) => new URL(response.url()).pathname === '/auth/github/callback',
    )
    await connect.click()
    expect((await callback).status()).toBe(303)
    await expect(page).toHaveURL(/\/settings\/link$/)
    await expect(
      page.getByRole('heading', { name: 'Link GitHub @dave to this aHoy account?' }),
    ).toBeVisible()
  }

  await openConfirmation()
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page).toHaveURL(/\/settings$/)
  await expect(connect).toBeVisible()
  expect(await (await page.request.get('/api/me')).json()).toMatchObject({
    github: 'none',
    google: true,
  })

  await openConfirmation()
  await page.getByRole('button', { name: 'Confirm', exact: true }).click()
  await expect(page).toHaveURL(/\/settings$/)
  const accounts = page.getByRole('region', { name: 'Connected accounts' })
  await expect(accounts.getByText('@dave')).toBeVisible()
  await page.goto('/')
  await page.getByRole('button', { name: 'New session' }).click()
  const dialog = page.getByRole('dialog', { name: 'New session' })
  await expect(dialog.getByRole('tab', { name: 'Repo' })).toHaveAttribute('aria-selected', 'true')
  await expect(dialog.getByRole('button', { name: /fixture\/public/ })).toBeVisible()
})
