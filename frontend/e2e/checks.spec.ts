// T58: the check loop end to end. Quiz me -> answer -> grading waypoint -> the knowledge map
// shows the claim moving (declared unsure -> challenged: the mock grades "partial", and a
// partial is not a pass); a sibling branch still shows the claim as declared.
import { resolve } from 'node:path'
import type { Page } from '@playwright/test'
import type { components } from '../src/api/schema.d.ts'
import { APP_ORIGIN } from './env.ts'
import { expect, holdOnNode, hoverWheelItem, signIn, test } from './fixtures.ts'

type Detail = {
  nodes: components['schemas']['GraphNode'][]
  steps: components['schemas']['StepOut'][]
}
const EVIDENCE = resolve(import.meta.dirname, '../e2e-evidence')
const headers = { Origin: APP_ORIGIN, 'X-Ahoy-CSRF': '1' }
const CLAIM = 'A README describes what a repository is.' // the mock's first intake claim (c1)

test.use({ viewport: { width: 1440, height: 900 } })

async function detail(page: Page, id: string): Promise<Detail> {
  const res = await page.request.get(`/api/sessions/${id}`)
  expect(res.status()).toBe(200)
  return (await res.json()) as Detail
}

async function settledDetail(page: Page, id: string, steps: number): Promise<Detail> {
  let last: Detail | undefined
  await expect
    .poll(
      async () => {
        last = await detail(page, id)
        return last.steps.length === steps && last.steps.every((s) => s.status === 'done')
      },
      { timeout: 30_000 },
    )
    .toBe(true)
  return last!
}

async function selectNode(page: Page, nodeId: string): Promise<void> {
  const nodes = page.getByRole('list', { name: 'Graph nodes' })
  if (!(await nodes.isVisible())) await page.getByText(/^Nodes \(/).click()
  await nodes.locator(`li[data-node-id="${nodeId}"] button`).click()
}

const side = (page: Page) => page.getByRole('complementary', { name: 'Selected node' })

/** The claim's row in the open knowledge map, with its status text. */
function mapRow(page: Page) {
  return page
    .getByRole('region', { name: 'Knowledge map' })
    .locator('li')
    .filter({ hasText: CLAIM })
}

async function openMap(page: Page): Promise<void> {
  const toggle = page.getByRole('button', { name: 'Knowledge map' })
  if ((await toggle.getAttribute('aria-pressed')) !== 'true') await toggle.click()
  await expect(page.getByRole('region', { name: 'Knowledge map' })).toBeVisible()
}

test('Quiz me, answer, grading waypoint: the map moves the claim; a sibling still shows it declared', async ({
  page,
}) => {
  test.setTimeout(120_000)
  await signIn(page, 'alice')
  const created = await page.request.post('/api/sessions', { headers, data: { repo_id: 7002 } })
  expect(created.status(), await created.text()).toBe(201)
  const { id } = (await created.json()) as { id: string }

  // Intake: mark the first claim Unsure (declared), Start -> Overview.
  await page.goto(`/s/${id}`)
  const intake = page.getByRole('region', { name: 'Intake' })
  await expect(intake.getByRole('button', { name: 'Start' })).toBeEnabled({ timeout: 30_000 })
  await intake.locator('.intake-marks').first().getByRole('button', { name: 'Unsure' }).click()
  await intake.getByRole('button', { name: 'Start' }).click()
  const d1 = await settledDetail(page, id, 2)
  const overview = d1.nodes.find((n) => n.kind === 'waypoint')!.id

  // Sibling branch: Deeper from the Overview, before any check.
  const deeper = await page.request.post(`/api/sessions/${id}/steer`, {
    headers,
    data: { parent_id: overview, wedge: 'deeper', instruction: 'Go one level deeper.' },
  })
  expect(deeper.status(), await deeper.text()).toBe(201)
  const d2 = await settledDetail(page, id, 3)
  const sibling = d2.nodes.find((n) => n.kind === 'waypoint' && n.id !== overview)!.id

  // Quiz me: the wheel (hold on the Overview, rest on Learn..., drag to the outer ring item).
  await page.reload()
  await selectNode(page, overview)
  await holdOnNode(page, overview)
  await hoverWheelItem(page, 'Explore…')
  await page.waitForTimeout(500)
  await expect(page.getByText('Proposed by the crew for this waypoint')).toBeVisible()
  await page.screenshot({ path: `${EVIDENCE}/v6-wheel-explore.png` })
  await hoverWheelItem(page, 'Learn…')
  await page.waitForTimeout(500)
  await expect(page.getByRole('menuitem', { name: 'Quiz me' })).toBeVisible()
  await page.screenshot({ path: `${EVIDENCE}/v6-wheel-learn.png` })
  await hoverWheelItem(page, 'Quiz me')
  await page.mouse.up()
  await expect(page.getByRole('menu', { name: /^Steering wheel for/ })).toHaveCount(0)
  const d3 = await settledDetail(page, id, 4)
  const quizStep = d3.steps.find((s) => s.wedge === 'quiz')!
  expect(quizStep.parent_node_id).toBe(overview)
  const quiz = d3.nodes.find((n) => n.kind === 'waypoint' && n.step_id === quizStep.id)!.id

  // Answer both questions in the quiz form; Submit grades them.
  await selectNode(page, quiz)
  const form = side(page).getByRole('region', { name: 'Quiz' })
  await expect(form).toBeVisible()
  await form.getByLabel('What does the mock script?').fill('Its answers and its tool calls.')
  await form.getByLabel('What does a README do?').fill('It says what the repository is.')
  await page.screenshot({ path: `${EVIDENCE}/v6-quiz.png` })
  await form.getByRole('button', { name: 'Submit' }).click()
  const d4 = await settledDetail(page, id, 5)
  const gradeStep = d4.steps.find((s) => s.wedge === 'quiz_answer')!
  expect(gradeStep.parent_node_id).toBe(quiz)
  const grading = d4.nodes.find((n) => n.kind === 'waypoint' && n.step_id === gradeStep.id)!.id

  // The grading waypoint shows its verdicts.
  await selectNode(page, grading)
  await expect(side(page).getByText('Mostly right.').first()).toBeVisible()
  await page.screenshot({ path: `${EVIDENCE}/v6-grading.png` })

  // The map on the grading waypoint: the claim moved off "Declared unsure".
  await openMap(page)
  await expect(mapRow(page)).toContainText('Challenged')
  await page.screenshot({ path: `${EVIDENCE}/v6-map.png` })

  // The sibling branch (never graded): still declared, the check did not reach it.
  await selectNode(page, sibling)
  await openMap(page)
  await expect(mapRow(page)).toContainText('Declared unsure')
  await expect(mapRow(page)).not.toContainText('Challenged')

  // And back on the Overview (before the check): declared too.
  await selectNode(page, overview)
  await openMap(page)
  await expect(mapRow(page)).toContainText('Declared unsure')

  // The API says the same: claim status is derived per node path.
  const claimsAt = async (nodeId: string) =>
    (await (await page.request.get(`/api/sessions/${id}/claims?node_id=${nodeId}`)).json()) as {
      text: string
      status: string
    }[]
  expect((await claimsAt(grading)).find((c) => c.text === CLAIM)?.status).toBe('challenged')
  expect((await claimsAt(sibling)).find((c) => c.text === CLAIM)?.status).toBe('declared_unsure')
})
