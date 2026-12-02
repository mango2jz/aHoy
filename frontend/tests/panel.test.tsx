import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Suspense, lazy } from 'react'
import { ErrorBoundary } from '../src/app/error-boundary'
import { SidePanel } from '../src/panel/side-panel'
import type { GraphNode } from '../src/graph/to-elements'

const fetchMock = vi.fn<typeof fetch>()
beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const base = {
  created_at: '2026-01-01T00:00:00Z',
  id: 'n1',
  model: 'm',
  parent_id: null,
  session_id: 's1',
  step_id: null,
}
const waypoint: GraphNode = {
  ...base,
  kind: 'waypoint',
  waypoint: {
    title: 'How auth works',
    summary: 'The **summary** text',
    key_points: ['point *one*', 'point two'],
    confidence: 'medium',
    code_refs: [
      { path: 'src/a.ts', start_line: 10, end_line: 12, note: 'entry', valid: true },
      { path: 'src/gone.ts', start_line: 1, end_line: 2, note: 'missing', valid: false },
    ],
    next_moves: [{ label: 'Deeper', instruction: 'Go deeper.' }],
  },
}
const panelW = async (node: GraphNode) => {
  const r = panel(node)
  await screen.findByRole('heading', { name: node.waypoint!.title })
  return r
}
const panel = (node: GraphNode | null) =>
  render(<SidePanel sessionId="s1" node={node} repo="o/r" sha="abc1234" />)

const fileBody = {
  path: 'src/a.ts',
  start_line: 5,
  end_line: 17,
  total_lines: 100,
  lines: Array.from({ length: 13 }, (_, i) => `const x${i + 5} = ${i + 5}`),
  clipped_lines: 0,
  truncated: false,
  github_url: 'https://github.com/o/r/blob/abc/src/a.ts#L10-L12',
}
const res = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

describe('waypoint panel', () => {
  it('renders all fields', async () => {
    const { container } = await panelW(waypoint)
    expect(screen.getByRole('heading', { name: 'How auth works' })).toBeTruthy()
    expect(container.querySelector('strong')?.textContent).toBe('summary')
    expect(container.querySelector('em')?.textContent).toBe('one')
    expect(screen.getByText('point two')).toBeTruthy()
    expect(screen.getByText(/medium/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'src/a.ts:10-12' })).toBeTruthy()
    expect(screen.getByText(/entry/)).toBeTruthy()
    expect(screen.getByText(/Go deeper\./)).toBeTruthy()
  })

  it('marks invalid refs and does not make them clickable', async () => {
    await panelW(waypoint)
    expect(screen.getByTitle('This reference could not be found in the repo')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /gone\.ts/ })).toBeNull()
    expect(screen.getByText(/src\/gone\.ts:1-2/)).toBeTruthy()
  })

  it('fetches the range with context and highlights cited lines', async () => {
    fetchMock.mockResolvedValue(res(200, fileBody))
    const { container } = await panelW(waypoint)
    fireEvent.click(screen.getByRole('button', { name: 'src/a.ts:10-12' }))
    expect(await screen.findByText('Open on GitHub')).toBeTruthy()
    const url = new URL(String(fetchMock.mock.calls[0]![0]), 'http://x')
    expect(url.pathname).toBe('/api/sessions/s1/files')
    expect(url.searchParams.get('path')).toBe('src/a.ts')
    expect(url.searchParams.get('start')).toBe('5')
    expect(url.searchParams.get('end')).toBe('17')
    const link = screen.getByText('Open on GitHub') as HTMLAnchorElement
    expect(link.href).toBe(fileBody.github_url)
    expect(link.rel).toBe('noopener noreferrer nofollow')
    const cited = [...container.querySelectorAll('.line[data-cited="true"] .ln')].map(
      (e) => e.textContent,
    )
    expect(cited).toEqual(['10', '11', '12'])
    expect(container.querySelectorAll('.line').length).toBe(13)
  })

  it.each([
    [404, 'file_not_found', /not in the repo/],
    [403, 'denylisted', /secrets/],
    [422, 'binary_file', /binary/],
    [503, 'snapshot_unavailable', /unavailable/],
  ])('shows human text for %i %s', async (status, reason, text) => {
    fetchMock.mockResolvedValue(res(status, { detail: { reason } }))
    await panelW(waypoint)
    fireEvent.click(screen.getByRole('button', { name: 'src/a.ts:10-12' }))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(text))
  })

  it('shows a loading state', async () => {
    fetchMock.mockReturnValue(new Promise(() => {}))
    await panelW(waypoint)
    fireEvent.click(screen.getByRole('button', { name: 'src/a.ts:10-12' }))
    expect(screen.getByRole('status').textContent).toMatch(/Loading/)
  })
})

describe('tool and other panels', () => {
  it('shows tool args, output and exit code as text', () => {
    const { container } = panel({
      ...base,
      kind: 'tool',
      tool: { name: 'shell', args: { cmd: 'ls' }, output: '<b>out</b>\nline2', exit_code: 2 },
    })
    expect(screen.getByTestId('tool-output').textContent).toBe('<b>out</b>\nline2')
    expect(container.querySelector('b')).toBeNull()
    expect(screen.getByText(/"cmd": "ls"/)).toBeTruthy()
    expect(screen.getByText('Exit code: 2')).toBeTruthy()
  })

  it('shows blocked command and reason', () => {
    panel({
      ...base,
      kind: 'blocked',
      tool: { name: 'shell', args: {}, output: '' },
      blocked: { command: 'rm -rf /', reason: 'not allowed', why: 'cleanup' },
    })
    expect(screen.getByText(/was blocked/)).toBeTruthy()
    expect(screen.getByText('rm -rf /')).toBeTruthy()
    expect(screen.getByText(/not allowed/)).toBeTruthy()
    expect(screen.getByText(/cleanup/)).toBeTruthy()
  })

  it('shows error text and root info', () => {
    panel({ ...base, kind: 'error', error: 'boom' })
    expect(screen.getByRole('alert').textContent).toBe('boom')
    cleanup()
    panel({ ...base, kind: 'root' })
    expect(screen.getByText('o/r @ abc1234')).toBeTruthy()
  })
})

describe('code viewer races and links', () => {
  it('ignores a stale response when another ref is opened', async () => {
    const wp = structuredClone(waypoint)
    wp.waypoint!.code_refs = [
      { path: 'src/a.ts', start_line: 10, end_line: 12, note: '', valid: true },
      { path: 'src/b.ts', start_line: 20, end_line: 21, note: '', valid: true },
    ]
    let resolveA!: (r: Response) => void
    fetchMock.mockImplementation((url) =>
      String(url).includes('src%2Fa.ts') || String(url).includes('path=src/a.ts')
        ? new Promise<Response>((r) => (resolveA = r))
        : Promise.resolve(
            res(200, {
              ...fileBody,
              path: 'src/b.ts',
              start_line: 15,
              end_line: 26,
              lines: Array.from({ length: 12 }, (_, i) => `b line ${i + 15}`),
            }),
          ),
    )
    const { container } = await panelW(wp)
    fireEvent.click(await screen.findByRole('button', { name: 'src/a.ts:10-12' }))
    fireEvent.click(screen.getByRole('button', { name: 'src/b.ts:20-21' }))
    await screen.findByText('b line 15')
    resolveA(res(200, fileBody))
    await new Promise((r) => setTimeout(r, 20))
    expect(screen.queryByText('const x5 = 5')).toBeNull()
    expect(container.querySelector('.line .tx')?.textContent).toContain('b line 15')
  })

  it('points Open on GitHub at the cited lines', async () => {
    fetchMock.mockResolvedValue(res(200, fileBody))
    await panelW(waypoint)
    fireEvent.click(await screen.findByRole('button', { name: 'src/a.ts:10-12' }))
    const link = (await screen.findByText('Open on GitHub')) as HTMLAnchorElement
    expect(link.href).toBe('https://github.com/o/r/blob/abc/src/a.ts#L10-L12')
    cleanup()
    fetchMock.mockResolvedValue(
      res(200, { ...fileBody, github_url: 'https://github.com/o/r/blob/abc/src/a.ts' }),
    )
    await panelW(waypoint)
    fireEvent.click(await screen.findByRole('button', { name: 'src/a.ts:10-12' }))
    expect(((await screen.findByText('Open on GitHub')) as HTMLAnchorElement).href).toBe(
      'https://github.com/o/r/blob/abc/src/a.ts#L10-L12',
    )
  })
})

describe('error boundary', () => {
  it('shows a retry message when a lazy import rejects and resets on key change', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const Bad = lazy(() => Promise.reject(new Error('chunk failed')))
    const ui = (key: string, child: React.ReactNode) => (
      <ErrorBoundary resetKey={key}>
        <Suspense fallback={<p>loading</p>}>{child}</Suspense>
      </ErrorBoundary>
    )
    const { rerender } = render(ui('a', <Bad />))
    expect((await screen.findByRole('alert')).textContent).toMatch(
      /Couldn't load this part of the page/,
    )
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
    rerender(ui('b', <p>fine</p>))
    expect(await screen.findByText('fine')).toBeTruthy()
  })
})

describe('SidePanel footer', () => {
  it('names the step and the keys while the wheel is open, else the usual sentence', () => {
    const { container, rerender } = render(
      <SidePanel sessionId="s1" node={null} repo="o/r" sha="abc" steering={{ step: 3 }} />,
    )
    const foot = container.querySelector('.foot')!
    expect(foot.textContent).toBe(
      'Steering step 3 · Arrow keys pick a direction, Enter steers, Esc cancels.',
    )
    expect(foot.querySelector('.num')?.textContent).toBe('3')
    rerender(
      <SidePanel sessionId="s1" node={null} repo="o/r" sha="abc" steering={{ step: null }} />,
    )
    expect(container.querySelector('.foot')!.textContent).toBe(
      'Steering · Arrow keys pick a direction, Enter steers, Esc cancels.',
    )
    rerender(<SidePanel sessionId="s1" node={null} repo="o/r" sha="abc" />)
    expect(container.querySelector('.foot')!.textContent).toContain('The next step sees only')
  })
})
