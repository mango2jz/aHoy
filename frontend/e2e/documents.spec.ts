// T58: document sessions end to end (success criterion 15). A user with no App installation
// opens a Link (mock fetcher) and uploads a PDF (real extraction in the ahoy-extract
// container through the runner); both reach an Intake node with no further input; marking and
// submitting shows the Overview; a second user gets "not found". The Link URL carries a canary
// token in its query string for the T30 secret scan.
import { resolve } from 'node:path'
import type { Page } from '@playwright/test'
import { linkCanary } from './env.ts'
import { expect, signIn, test } from './fixtures.ts'

const PDF = resolve(import.meta.dirname, 'fixtures/paper.pdf')
const EVIDENCE = resolve(import.meta.dirname, '../e2e-evidence')

test.use({ viewport: { width: 1440, height: 900 } })

async function openDialog(page: Page, tab: 'Repo' | 'Link' | 'Upload') {
  await page.goto('/')
  await page.getByRole('button', { name: 'New session' }).click()
  const dialog = page.getByRole('dialog', { name: 'New session' })
  await dialog.getByRole('tab', { name: tab }).click()
  return dialog
}

/** Wait for the document's Intake node: no input is needed between create and Intake. */
async function expectIntake(page: Page): Promise<string> {
  await expect(page).toHaveURL(/\/s\/[^/]+$/)
  const intake = page.getByRole('region', { name: 'Intake' })
  await expect(intake).toBeVisible({ timeout: 60_000 })
  await expect(intake.getByRole('button', { name: 'Start' })).toBeEnabled({ timeout: 30_000 })
  await expect(page.getByRole('list', { name: 'Graph nodes', includeHidden: true })).toBeAttached()
  return page.url().split('/s/')[1]!
}

/** Mark the first claim known, the second unsure, then Start: the Overview appears. */
async function markAndStart(page: Page): Promise<void> {
  const intake = page.getByRole('region', { name: 'Intake' })
  const groups = intake.locator('.intake-marks')
  await groups.nth(0).getByRole('button', { name: 'Known', exact: true }).click()
  await expect(groups.nth(0).getByRole('button', { name: 'Known', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await groups.nth(1).getByRole('button', { name: 'Unsure' }).click()
  await intake.getByRole('button', { name: 'Start' }).click()
  const nodes = page.getByRole('list', { name: 'Graph nodes', includeHidden: true })
  await expect(nodes.locator('li[data-kind="waypoint"]').getByText('Mock answer')).toBeAttached({
    timeout: 60_000,
  })
  await expect(page.getByRole('complementary', { name: 'Selected node' })).toBeVisible()
}

/** Open the Overview's first cited passage: the text viewer shows it highlighted as plain text. */
async function openCitedPassage(page: Page, link: boolean): Promise<void> {
  const panel = page.getByRole('complementary', { name: 'Selected node' })
  const refs = panel.getByRole('list', { name: 'Document references' })
  await expect(refs).toBeVisible()
  await refs.getByRole('button').first().click()
  const viewer = panel.getByRole('region', { name: 'Document text' })
  await expect(viewer).toBeVisible()
  await expect(viewer.locator('mark').first()).toBeVisible()
  await expect(viewer.locator('a, img, script, h1 a')).toHaveCount(link ? 1 : 0)
  const original = viewer.getByRole('link', { name: 'Open original' })
  if (link) {
    await expect(original).toHaveAttribute('rel', 'noopener noreferrer nofollow')
    await expect(original).toHaveAttribute('target', '_blank')
  } else {
    await expect(original).toHaveCount(0)
  }
}

test.describe.serial('v6 documents', () => {
  let linkId = ''
  let uploadId = ''

  test('Link: notice, intake with no further input, mark and submit shows the Overview', async ({
    page,
  }) => {
    await signIn(page, 'mallory') // mallory has no repo access: no App installation needed
    const dialog = await openDialog(page, 'Link')
    await expect(dialog.getByRole('tab', { name: 'Repo' })).toBeVisible()
    await expect(dialog.getByRole('tab', { name: 'Link' })).toHaveAttribute('aria-selected', 'true')
    await dialog
      .getByLabel('Page or PDF URL')
      .fill(`https://docs.example.test/paper?token=${linkCanary()}`)
    await page.screenshot({ path: `${EVIDENCE}/v6-home-tabs.png` })
    await dialog.getByRole('button', { name: 'Open link' }).click()
    // First document of this user: the notice asks once, then the session is made.
    await dialog.getByRole('button', { name: 'I understand' }).click()
    linkId = await expectIntake(page)
    await page.screenshot({ path: `${EVIDENCE}/v6-intake.png` })
    await markAndStart(page)
    await openCitedPassage(page, true)
    await page.screenshot({ path: `${EVIDENCE}/v6-text-viewer.png` })
  })

  test('Upload: a PDF is extracted, intake with no further input, then the Overview', async ({
    page,
  }) => {
    await signIn(page, 'mallory')
    const dialog = await openDialog(page, 'Upload')
    await dialog.getByLabel('Drop a PDF or choose a file').setInputFiles(PDF)
    await expect(dialog.getByText('Selected: paper.pdf')).toBeVisible()
    await dialog.getByRole('button', { name: 'Upload PDF' }).click() // notice already accepted
    uploadId = await expectIntake(page)
    await markAndStart(page)
    await openCitedPassage(page, false)
    const detail = await (await page.request.get(`/api/sessions/${uploadId}`)).json()
    expect(detail.source_kind).toBe('upload_pdf')
    expect(detail.status).toBe('ready')
  })

  test('the session list names documents by title and host or file name, never the URL', async ({
    page,
  }) => {
    await signIn(page, 'mallory')
    await page.goto('/')
    const list = page.locator('ul.sessions')
    await expect(
      list.getByRole('button', { name: /A fixture document · docs\.example\.test/ }),
    ).toBeVisible()
    await expect(list.getByRole('button', { name: /paper\.pdf/ })).toBeVisible()
    const html = await page.content()
    expect(html).not.toContain(linkCanary())
    expect(html).not.toContain('token=')
    expect(html).not.toContain('https://docs.example.test')
    await expect(page.getByText('/paper?', { exact: false })).toHaveCount(0)
  })

  test('a second user gets Not found for a document session', async ({ page }) => {
    expect(linkId && uploadId).toBeTruthy()
    await signIn(page, 'bob')
    for (const id of [linkId, uploadId]) {
      expect((await page.request.get(`/api/sessions/${id}`)).status()).toBe(404)
      await page.goto(`/s/${id}`)
      await expect(page.getByText('Session not found.')).toBeVisible()
    }
  })
})
