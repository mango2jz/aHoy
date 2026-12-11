import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../src/app/app'
import { SessionList, type SessionOut } from '../src/home/session-list'

const fetchMock = vi.fn<typeof fetch>()
const assign = vi.fn()
const push = vi.spyOn(window.history, 'pushState')

/** An error response exactly as FastAPI builds it: `{"detail": <x>}`. */
function apiError(status: number, detail: unknown): Response {
  return json(status, { detail })
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const me = {
  id: 'u1',
  login: 'alice',
  avatar_url: 'https://a/x.png',
  github: 'linked',
  google: false,
  private_repo_notice_ack: false,
}
const repo = {
  id: 7,
  full_name: 'fixture/demo',
  default_branch: 'main',
  private: true,
  installation_id: 1,
}
const session = {
  id: 's1',
  repo_id: 7,
  repo_full_name: 'fixture/demo',
  source_kind: 'github_repo',
  ref: 'main',
  commit_sha: 'abcdef1234567890',
  created_at: new Date(Date.now() - 3 * 3600_000).toISOString(),
  owner: 'alice',
  is_owner: true,
  private: true,
  shared: true,
  status: 'ready',
  status_reason: null,
}

type Handler = (init: RequestInit | undefined) => Response
let routes: Record<string, Handler | Handler[]>

function route(method: string, path: string, h: Handler | Handler[]): void {
  routes[`${method} ${path}`] = h
}

function calls(method: string, path: string): RequestInit[] {
  return fetchMock.mock.calls
    .filter(([u, i]) => u === path && (i?.method ?? 'GET') === method)
    .map(([, i]) => i ?? {})
}

beforeEach(() => {
  routes = {}
  fetchMock.mockReset()
  fetchMock.mockImplementation((url, init) => {
    const key = `${init?.method ?? 'GET'} ${String(url)}`
    const h = routes[key]
    if (!h) return Promise.resolve(json(404, { detail: `unmocked ${key}` }))
    const fn = Array.isArray(h) ? h.shift()! : h
    return Promise.resolve(fn(init))
  })
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('location', { assign, pathname: '/' })
  assign.mockReset()
  push.mockClear()
  route('GET', '/api/me', () => json(200, me))
  route('GET', '/api/sessions', () => json(200, [session]))
  route('GET', '/api/repos', () =>
    json(200, {
      github: 'linked',
      install_url: 'https://github.com/apps/x/installations/new',
      repos: [repo],
    }),
  )
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

async function openPicker(): Promise<void> {
  render(<App pathname="/" />)
  const btn = await screen.findByRole('button', { name: 'New session' })
  await waitFor(() => expect(btn).toHaveProperty('disabled', false))
  btn.focus() // a real click focuses the button; fireEvent.click does not
  fireEvent.click(btn)
  await screen.findByRole('dialog')
}

async function pickRepo(): Promise<void> {
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(await dialog.findByRole('button', { name: /fixture\/demo/ }))
  fireEvent.click(dialog.getByRole('button', { name: 'Open repo' }))
}

describe('session list', () => {
  it('waits for account data and retries it after a load failure', async () => {
    route('GET', '/api/me', [() => apiError(500, 'failed'), () => json(200, me)])
    render(<App pathname="/" />)
    const button = screen.getByRole('button', { name: 'New session' })
    expect(button).toHaveProperty('disabled', true)
    fireEvent.click(button)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect((await screen.findByRole('alert')).textContent).toContain('Could not load your account.')
    expect(button).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(button).toHaveProperty('disabled', false))
    fireEvent.click(button)
    expect(screen.getByRole('dialog', { name: 'New session' })).toBeTruthy()
    expect(calls('GET', '/api/me')).toHaveLength(2)
  })

  it('shows repo, ref, short SHA, status, relative time and Shared', async () => {
    render(<App pathname="/" />)
    const row = await screen.findByRole('button', { name: /fixture\/demo/ })
    expect(row.textContent).toContain('main')
    expect(row.textContent).toContain('abcdef1')
    expect(row.textContent).not.toContain('abcdef12')
    expect(row.textContent).toContain('ready')
    expect(row.textContent).toContain('3 hours ago')
    expect(row.textContent).toContain('Shared')
    fireEvent.click(row)
    expect(push).toHaveBeenCalledWith(null, '', '/s/s1')
  })

  it('shows a retry banner on 503', async () => {
    route('GET', '/api/sessions', [
      () => apiError(503, 'github_unavailable'),
      () => json(200, [session]),
    ])
    render(<App pathname="/" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('fixture/demo')).toBeTruthy()
  })
})

describe('repo picker', () => {
  it('starts on Link and skips the disabled Repo tab when reconnect is needed', async () => {
    route('GET', '/api/me', () => json(200, { ...me, github: 'reconnect', google: true }))
    await openPicker()
    expect(screen.getByText('Reconnect GitHub to see your repo sessions.')).toBeTruthy()
    const repoTab = screen.getByRole('tab', { name: 'Repo' })
    const linkTab = screen.getByRole('tab', { name: 'Link' })
    const uploadTab = screen.getByRole('tab', { name: 'Upload' })
    expect(repoTab).toHaveProperty('disabled', true)
    expect(linkTab.getAttribute('aria-selected')).toBe('true')
    expect(document.activeElement).toBe(linkTab)
    fireEvent.keyDown(linkTab, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(uploadTab)
    fireEvent.keyDown(uploadTab, { key: 'ArrowRight' })
    expect(document.activeElement).toBe(linkTab)
    expect(calls('GET', '/api/repos')).toHaveLength(0)
  })

  it('offers to connect GitHub when a repo create returns github_not_linked', async () => {
    route('POST', '/api/sessions', () => apiError(409, 'github_not_linked'))
    await openPicker()
    await pickRepo()
    const connect = await screen.findByRole('link', { name: 'Connect GitHub to open repos' })
    expect(connect.getAttribute('href')).toBe('/settings?connect=github')
  })

  it('shows Install on GitHub when there are no repos', async () => {
    route('GET', '/api/repos', () =>
      json(200, {
        github: 'linked',
        install_url: 'https://github.com/apps/x/installations/new',
        repos: [],
      }),
    )
    await openPicker()
    const link = await screen.findByRole('link', { name: 'Install on GitHub' })
    expect(link.getAttribute('href')).toBe('https://github.com/apps/x/installations/new')
  })

  it('creates a session with the default branch and navigates', async () => {
    route('POST', '/api/sessions', () => json(201, { ...session, id: 'new1' }))
    await openPicker()
    await pickRepo()
    await waitFor(() => expect(push).toHaveBeenCalledWith(null, '', '/s/new1'))
    expect(JSON.parse(calls('POST', '/api/sessions')[0]!.body as string)).toEqual({
      source: { kind: 'github_repo', repo_id: 7 },
    })
  })

  it('shows a 429 message inline, or a fallback sentence per reason', async () => {
    route('POST', '/api/sessions', [
      () => json(429, { detail: { reason: 'session_limit', message: 'You have 50 sessions.' } }),
      () => json(429, { detail: { reason: 'quota_exceeded' } }),
    ])
    await openPicker()
    await pickRepo()
    expect((await screen.findByRole('alert')).textContent).toBe('You have 50 sessions.')
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Open repo' }))
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toBe(
        "You've used today's step allowance. Try again tomorrow.",
      ),
    )
  })

  it('409 -> notice -> ack -> retry -> navigate; Esc closes the dialog', async () => {
    route('POST', '/api/sessions', [
      () => apiError(409, 'private_repo_notice_required'),
      () => json(201, { ...session, id: 'new2' }),
    ])
    route('POST', '/api/me/private-repo-notice', () => json(200, {}))
    await openPicker()
    await pickRepo()
    const dialog = await screen.findByRole('dialog', { name: 'Private repository' })
    expect(dialog.getAttribute('aria-modal')).toBe('true')
    expect(dialog.textContent).toContain('Google Gemini')
    fireEvent.click(screen.getByRole('button', { name: 'I understand' }))
    await waitFor(() => expect(push).toHaveBeenCalledWith(null, '', '/s/new2'))
    expect(calls('POST', '/api/me/private-repo-notice')).toHaveLength(1)
    expect(calls('POST', '/api/sessions')).toHaveLength(2)
  })

  it('Cancel on the notice does not ack', async () => {
    route('POST', '/api/sessions', () => apiError(409, 'private_repo_notice_required'))
    await openPicker()
    await pickRepo()
    await screen.findByRole('dialog', { name: 'Private repository' })
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Private repository' })).toBeNull(),
    )
    expect(calls('POST', '/api/me/private-repo-notice')).toHaveLength(0)
  })

  it('404 repo_not_found (string detail) shows a message', async () => {
    route('POST', '/api/sessions', () => apiError(404, 'repo_not_found'))
    await openPicker()
    await pickRepo()
    expect((await screen.findByRole('alert')).textContent).toContain('no longer has access')
  })

  it('notice dialog traps Tab, moves focus in, and Esc restores focus', async () => {
    route('POST', '/api/sessions', () => apiError(409, 'private_repo_notice_required'))
    await openPicker()
    await pickRepo()
    const dialog = await screen.findByRole('dialog', { name: 'Private repository' })
    const ok = within(dialog).getByRole('button', { name: 'I understand' })
    const cancel = within(dialog).getByRole('button', { name: 'Cancel' })
    expect(document.activeElement).toBe(ok)
    cancel.focus()
    fireEvent.keyDown(document, { key: 'Tab' })
    expect(document.activeElement).toBe(ok)
    fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(cancel)
    fireEvent.keyDown(document, { key: 'Escape' })
    await screen.findByRole('dialog', { name: 'New session' })
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'New session' }))
  })

  it.each([
    ['bad_ref', 'not a valid branch'],
    ['ref_not_found', 'was not found'],
    ['ref_not_on_default_branch', 'reachable from the default branch'],
    ['tree_truncated', 'too large for GitHub'],
    ['too_many_files', 'too many files'],
    ['repo_too_large', 'too large'],
    ['something_new', 'could not be created'],
  ])('422 %s shows a message', async (reason, text) => {
    route('POST', '/api/sessions', () => apiError(422, { reason }))
    await openPicker()
    await pickRepo()
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain(text)
  })
})

describe('sign-in and sign-out', () => {
  it('shows Google only when enabled and navigates to the Google login route', async () => {
    vi.stubGlobal('location', { assign, pathname: '/signin' })
    route('GET', '/api/me', () => apiError(401, 'unauthenticated'))
    route('GET', '/auth/providers', () => json(200, { github: true, google: true }))
    render(<App pathname="/signin" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in with Google' }))
    expect(assign).toHaveBeenCalledWith('/auth/google/login')
  })

  it('keeps GitHub sign-in available without an error when discovery is rate-limited', async () => {
    vi.stubGlobal('location', { assign, pathname: '/signin' })
    route('GET', '/api/me', () => apiError(401, 'unauthenticated'))
    route('GET', '/auth/providers', () => apiError(429, 'rate limited'))
    render(<App pathname="/signin" />)
    await waitFor(() => expect(calls('GET', '/auth/providers')).toHaveLength(1))
    expect(screen.getByRole('button', { name: 'Sign in with GitHub' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Sign in with Google' })).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('sign-in button navigates to the GitHub login route', async () => {
    window.history.replaceState(null, '', '/signin')
    vi.stubGlobal('location', { assign, pathname: '/signin' })
    route('GET', '/api/me', () => apiError(401, 'unauthenticated'))
    render(<App pathname="/signin" />)
    expect(
      screen.getByText(
        'aHoy reads the repos, pages and PDFs you choose and sends context to Google Gemini.',
      ),
    ).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with GitHub' }))
    expect(assign).toHaveBeenCalledWith('/auth/github/login')
  })

  it('sign out posts /auth/logout then goes to /signin', async () => {
    route('POST', '/auth/logout', () => new Response(null, { status: 204 }))
    render(<App pathname="/" />)
    fireEvent.click(await screen.findByRole('button', { name: /alice/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }))
    await waitFor(() => expect(assign).toHaveBeenCalledWith('/signin'))
    expect(calls('POST', '/auth/logout')).toHaveLength(1)
  })

  describe('avatar menu keyboard and dismissal', () => {
    it.each([null, '', me.avatar_url])(
      'shows only initials for an avatar URL of %j',
      async (avatar_url) => {
        route('GET', '/api/me', () => json(200, { ...me, avatar_url }))
        render(<App pathname="/" />)
        const button = await screen.findByRole('button', { name: 'alice' })
        expect(button.querySelector('.avatar')?.textContent).toBe('A')
        expect(button.querySelector('img')).toBeNull()
      },
    )

    async function openMenu(): Promise<HTMLElement> {
      render(<App pathname="/" />)
      const btn = await screen.findByRole('button', { name: /alice/ })
      btn.focus()
      fireEvent.click(btn)
      return btn
    }

    it('focuses the first item on open and Arrow keys move between items', async () => {
      await openMenu()
      const settings = screen.getByRole('menuitem', { name: 'Settings' })
      const out = screen.getByRole('menuitem', { name: 'Sign out' })
      expect(document.activeElement).toBe(settings)
      fireEvent.keyDown(settings, { key: 'ArrowDown' })
      expect(document.activeElement).toBe(out)
      fireEvent.keyDown(out, { key: 'ArrowDown' })
      expect(document.activeElement).toBe(settings) // wraps
      fireEvent.keyDown(settings, { key: 'ArrowUp' })
      expect(document.activeElement).toBe(out)
    })

    it('Escape closes and returns focus to the button', async () => {
      const btn = await openMenu()
      fireEvent.keyDown(screen.getByRole('menuitem', { name: 'Sign out' }), { key: 'Escape' })
      expect(screen.queryByRole('menu')).toBeNull()
      expect(document.activeElement).toBe(btn)
    })

    it('a click outside closes it', async () => {
      await openMenu()
      fireEvent.mouseDown(document.body)
      expect(screen.queryByRole('menu')).toBeNull()
    })
  })
})

describe('session list document names', () => {
  const base = {
    repo_id: null,
    repo_full_name: null,
    ref: null,
    commit_sha: null,
    private: true,
    shared: false,
    status_reason: null,
    created_at: '2026-01-01T00:00:00Z',
    owner: 'alice',
    is_owner: true,
    doc_title: null,
    doc_host: null,
    doc_file_name: null,
  }
  it('shows title · host for Link, the file name for Upload, and a plain reason on failure', () => {
    const sessions: SessionOut[] = [
      {
        ...base,
        id: 'l',
        source_kind: 'web_url',
        status: 'ready',
        doc_title: 'Field notes',
        doc_host: 'example.com',
      },
      {
        ...base,
        id: 'u',
        source_kind: 'upload_pdf',
        status: 'ready',
        doc_title: 'A paper',
        doc_file_name: 'notes.pdf',
      },
      {
        ...base,
        id: 'f',
        source_kind: 'web_url',
        status: 'failed',
        status_reason: 'fetch_failed',
      },
    ]
    render(<SessionList sessions={sessions} onOpen={() => undefined} />)
    const rows = screen.getAllByRole('listitem').map((li) => li.querySelector('.repo')!.textContent)
    expect(rows).toEqual(
      [' Field notes · example.com', ' notes.pdf', ' Link'].map((t) => t.replace(' ', ' ')),
    )
    expect(screen.getByText(/failed: The page couldn't be fetched/)).toBeTruthy()
  })
})
