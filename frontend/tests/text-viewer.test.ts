// @vitest-environment jsdom
import { createElement } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { DocumentPassage, TextViewer, quoteHighlights } from '../src/panel/text-viewer'
import type { components } from '../src/api/schema'

afterEach(cleanup)

const document: components['schemas']['DocumentOut'] = {
  section: 'p12',
  title: 'Page 12',
  start_par: 3,
  end_par: 4,
  total_paragraphs: 4,
  truncated: false,
  paragraphs: [
    { n: 3, text: 'A <script> and **bold**. This' },
    { n: 4, text: 'quote ends here.' },
  ],
  final_url: 'https://example.test/original',
}
const citation: components['schemas']['DocRef'] = {
  kind: 'doc',
  section_id: 'p12',
  start_par: 3,
  end_par: 4,
  quote: 'this  QUOTE',
  valid: true,
  note: '',
}

it('renders literal source text and highlights only the cited span across paragraphs', () => {
  const view = render(
    createElement(DocumentPassage, { document, citation, link: true, onClose: vi.fn() }),
  )
  expect(view.container.textContent).toContain('<script> and **bold**')
  expect(view.container.querySelector('script, strong')).toBeNull()
  expect([...view.container.querySelectorAll('mark')].map((mark) => mark.textContent)).toEqual([
    'This',
    'quote',
  ])
  expect(screen.getByText('p. 12 ¶3').classList.contains('num')).toBe(true)
  const original = screen.getByRole('link', { name: 'Open original' })
  expect(original.getAttribute('href')).toBe(document.final_url)
  expect(original.getAttribute('rel')).toBe('noopener noreferrer nofollow')
})

it('offers no original for Upload and marks no text when the quote is absent', () => {
  const view = render(
    createElement(DocumentPassage, { document, citation, link: false, onClose: vi.fn() }),
  )
  expect(view.queryByRole('link', { name: 'Open original' })).toBeNull()
  expect(quoteHighlights(document.paragraphs, 'missing quote')).toEqual([null, null])
})

it('keeps focus on Back to waypoint when the loaded passage replaces the loading view', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify(document), { status: 200 })),
  )
  render(createElement(TextViewer, { id: 's', citation, link: false, onClose: vi.fn() }))
  expect(globalThis.document.activeElement?.textContent).toBe('Back to waypoint')
  await screen.findByText('p. 12 ¶3')
  const back = screen.getByRole('button', { name: 'Back to waypoint' })
  expect(globalThis.document.activeElement).toBe(back)
  vi.unstubAllGlobals()
})
