// @vitest-environment jsdom
import { createElement } from 'react'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SourceTabs } from '../src/home/source-tabs'
import { IntakePanel, intakeBody, retryIntakeStep, submitIntake } from '../src/intake/intake-panel'
import type { components } from '../src/api/schema'
import { toElements, type GraphNode } from '../src/graph/to-elements'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status })

it('sends only touched marks, and Skip sends zero body bytes', async () => {
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockImplementation(async () => json({ step_id: 'step' }, 201))
  vi.stubGlobal('fetch', fetch)

  await submitIntake(
    's',
    intakeBody(
      { c2: 'unsure' },
      [{ text: '  An added claim.  ', mark: 'known' }, { text: '' }],
      ' Understand the model ',
    ),
  )
  await submitIntake('s')

  expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body))).toEqual({
    marks: [{ claim_id: 'c2', mark: 'unsure' }],
    added: [{ text: 'An added claim.', mark: 'known' }],
    goal: 'Understand the model',
  })
  expect(fetch.mock.calls[1]?.[1]?.body).toBeUndefined()
})

it('retries each failed startup step through its own route', async () => {
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockImplementation(async () => json({ step_id: 'new' }, 201))
  vi.stubGlobal('fetch', fetch)
  await retryIntakeStep('s', 'intake')
  await retryIntakeStep('s', 'overview')
  expect(fetch.mock.calls.map(([path, init]) => [path, init?.method])).toEqual([
    ['/api/sessions/s/intake/retry', 'POST'],
    ['/api/sessions/s/overview/retry', 'POST'],
  ])
})

it('acknowledges the document notice and retries the selected Link', async () => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async (path) => {
    if (path === '/api/repos') return json({ github: 'linked', repos: [], install_url: '' })
    if (path === '/api/me/document-notice') return new Response(null, { status: 204 })
    if (fetch.mock.calls.filter(([url]) => url === '/api/sessions').length === 1)
      return json({ detail: { reason: 'document_notice_required' } }, 409)
    return json({ id: 'created' }, 201)
  })
  vi.stubGlobal('fetch', fetch)
  const created = vi.fn()
  render(createElement(SourceTabs, { repoEnabled: true, onClose: vi.fn(), onCreated: created }))
  fireEvent.click(screen.getByRole('tab', { name: 'Link' }))
  fireEvent.change(screen.getByLabelText('Page or PDF URL'), {
    target: { value: 'https://example.test/paper' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Open link' }))
  fireEvent.click(await screen.findByRole('button', { name: 'I understand' }))
  await vi.waitFor(() => expect(created).toHaveBeenCalledWith('created'))
  const posts = fetch.mock.calls.filter(([, init]) => init?.method === 'POST')
  expect(posts.map(([path]) => path)).toEqual([
    '/api/sessions',
    '/api/me/document-notice',
    '/api/sessions',
  ])
  expect(JSON.parse(String(posts[2]?.[1]?.body))).toEqual({
    source: { kind: 'web_url', url: 'https://example.test/paper' },
  })
  expect(posts[0]?.[1]?.body).toBe(posts[2]?.[1]?.body)
})

it('pulses the active intake diamond until an Overview is admitted', () => {
  const root: GraphNode = {
    id: 'root',
    parent_id: null,
    kind: 'root',
    session_id: 's',
    step_id: null,
    model: '',
    created_at: '2026-12-08T00:00:00Z',
  }
  const intake: GraphNode = {
    ...root,
    id: 'intake',
    parent_id: root.id,
    kind: 'intake',
    step_id: 'i',
  }
  const classes = (elements: ReturnType<typeof toElements>) =>
    String(elements.find((element) => element.data.id === intake.id)?.classes)
  expect(classes(toElements([root, intake]))).toContain('pulse')
  expect(
    classes(
      toElements([root, intake], {
        steps: [
          {
            id: 'overview',
            parent_node_id: intake.id,
            wedge: 'overview',
            status: 'queued',
            error: null,
            dismissed: false,
          },
        ],
      }),
    ),
  ).not.toContain('pulse')
})

describe('IntakePanel', () => {
  const intake = {
    title: 'A source',
    summary: 'What it relies on.',
    claims: [
      { kind: 'core', text: 'Claim A.', load_bearing: true, refs: [] },
      { kind: 'prerequisite', text: 'Claim B.', load_bearing: false, refs: [] },
    ],
  } as unknown as components['schemas']['Intake']
  const claim = (id: string, text: string, alias_no: number, over: object = {}) => ({
    id,
    text,
    alias_no,
    origin: 'intake_candidate',
    origin_node_id: 'n',
    session_id: 's',
    kind: 'core',
    load_bearing: false,
    key_point_index: null,
    created_at: '2026-01-01T00:00:00Z',
    event_ids: [],
    status: 'unassessed',
    ...over,
  })
  // Out of order, plus a claim that is not this node's candidate: matching sorts and filters.
  const good = [
    claim('cB', 'Claim B.', 2),
    claim('other', 'Claim A.', 1, { origin: 'key_point' }),
    claim('cA', 'Claim A.', 1),
  ]

  function setup(claimsResponses: unknown[][]) {
    const posts: { url: string; body: BodyInit | null | undefined }[] = []
    let gets = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
        const u = String(url)
        if (init?.method === 'POST') {
          posts.push({ url: u, body: init.body })
          return json({ step_id: 'step' }, 201)
        }
        if (u.startsWith('/api/sessions/s/claims')) {
          const body = claimsResponses[Math.min(gets, claimsResponses.length - 1)]
          gets += 1
          return json(body)
        }
        return json({}, 404)
      }),
    )
    const onStarted = vi.fn()
    render(
      createElement(IntakePanel, {
        id: 's',
        nodeId: 'n',
        intake,
        editable: true,
        submitted: false,
        onStarted,
      }),
    )
    return { posts, onStarted, claimGets: () => gets }
  }

  const markButton = async (claimText: string, mark: string) =>
    within(await screen.findByRole('group', { name: claimText })).getByRole('button', {
      name: mark,
    })

  it('matches candidates, sends only touched marks, and un-marking drops a mark', async () => {
    const { posts, onStarted } = setup([good])
    fireEvent.click(await markButton('Claim A.', 'Known'))
    const unsure = await markButton('Claim B.', 'Unsure')
    fireEvent.click(unsure)
    expect(unsure.getAttribute('aria-pressed')).toBe('true')
    fireEvent.click(unsure) // pressed again: un-marked
    expect(unsure.getAttribute('aria-pressed')).toBe('false')
    fireEvent.click(screen.getByRole('button', { name: 'Start' }))
    await vi.waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]!.url).toBe('/api/sessions/s/intake')
    expect(JSON.parse(String(posts[0]!.body))).toEqual({
      marks: [{ claim_id: 'cA', mark: 'known' }],
      added: [],
    })
    await vi.waitFor(() => expect(onStarted).toHaveBeenCalledExactlyOnceWith('step'))
  })

  it('Skip sends no body at all, even with marks set', async () => {
    const { posts } = setup([good])
    fireEvent.click(await markButton('Claim A.', 'Known'))
    fireEvent.click(screen.getByRole('button', { name: 'Skip' }))
    await vi.waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]!.url).toBe('/api/sessions/s/intake')
    expect(posts[0]!.body).toBeUndefined()
  })

  it('offers Reload claims when the candidates do not match, and matches after reloading', async () => {
    const { claimGets } = setup([
      [claim('cA', 'Something else.', 1), claim('cB', 'Claim B.', 2)],
      good,
    ])
    fireEvent.click(await screen.findByRole('button', { name: 'Reload claims' }))
    expect(screen.queryByRole('group', { name: 'Claim A.' })).toBeNull()
    await markButton('Claim A.', 'Known')
    expect(claimGets()).toBe(2)
    expect(screen.queryByRole('button', { name: 'Reload claims' })).toBeNull()
  })

  it('shows a plain reason when the intake was already submitted elsewhere', async () => {
    setup([good])
    vi.mocked(fetch).mockImplementationOnce(async () =>
      json({ detail: { reason: 'intake_conflict' } }, 409),
    )
    await markButton('Claim A.', 'Known')
    fireEvent.click(screen.getByRole('button', { name: 'Skip' }))
    expect((await screen.findByRole('alert')).textContent).toBe(
      'Intake was already submitted, perhaps in another tab. Reload the page.',
    )
  })
})
