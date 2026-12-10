import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { createElement } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { components } from '../src/api/schema'
import { RemoteBadge, RepoCrumb, TopBar } from '../src/app/top-bar'
import { WaypointPanel } from '../src/panel/waypoint-panel'

afterEach(cleanup)

const passage: components['schemas']['DocRef'] = {
  kind: 'doc',
  section_id: 'intro',
  start_par: 1,
  end_par: 2,
  quote: 'The source passage.',
  note: 'Read the introduction.',
  valid: true,
}

const waypoint: components['schemas']['Waypoint'] = {
  title: 'How the source works',
  confidence: 'high',
  summary: 'A short summary.',
  key_points: [
    { text: 'Verified.', basis: 'source_verified', ref_ids: [0] },
    { text: 'Unverified.', basis: 'source_unverified', ref_ids: [] },
    { text: 'Inferred.', basis: 'inference', ref_ids: [] },
  ],
  assumptions: ['The input is sorted.'],
  open_questions: ['What if a record is missing?'],
  refs: [passage],
  next_moves: [],
}

describe('v6 waypoint panel', () => {
  it('labels key-point basis, separates lists and opens a valid document reference only', () => {
    const onOpenDocRef = vi.fn()
    render(
      createElement(WaypointPanel, {
        sessionId: 'session',
        waypoint: { ...waypoint, refs: [passage, { ...passage, valid: false, start_par: 3 }] },
        onOpenDocRef,
      }),
    )
    // Each badge pairs a glyph with its label (check, warning, open diamond), never "⚠" text.
    const badges = [...document.querySelectorAll('.kp .basis')]
    expect(badges.map((b) => b.textContent)).toEqual([
      'in source',
      'in source · not verified',
      "model's inference",
    ])
    for (const badge of badges) expect(badge.querySelector('svg[aria-hidden="true"]')).toBeTruthy()
    expect(badges[2]!.querySelector('path')!.getAttribute('d')).toBe('M8 2.5 13.5 8 8 13.5 2.5 8Z')
    expect(
      screen.getByRole('heading', { name: 'Assumptions' }).nextElementSibling?.textContent,
    ).toBe('The input is sorted.')
    expect(
      screen.getByRole('heading', { name: 'Open questions' }).nextElementSibling?.textContent,
    ).toBe('What if a record is missing?')
    expect(screen.getAllByRole('button')).toHaveLength(1)
    const ref = screen.getByRole('button', { name: '§intro ¶1–2' })
    expect(ref.querySelector('.num')?.textContent).toBe('1–2')
    fireEvent.click(ref)
    expect(onOpenDocRef).toHaveBeenCalledWith(passage)
  })

  it('submits labelled quiz answers as question IDs and text, with no verdict yet', () => {
    const onSteer = vi.fn()
    const quiz: components['schemas']['QuizWaypoint'] = {
      ...waypoint,
      quiz: [
        { id: 'q1', question: 'How does it start?', target: { key_point: 0 } },
        { id: 'q2', question: 'What happens next?', target: { key_point: 1 } },
      ],
    }
    render(createElement(WaypointPanel, { sessionId: 'session', waypoint: quiz, onSteer }))
    expect(screen.queryByRole('heading', { name: 'Verdicts' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
    expect(onSteer).not.toHaveBeenCalled()
    expect(screen.getByRole('alert').textContent).toBe('Answer at least one question.')
    fireEvent.change(screen.getByLabelText('How does it start?'), {
      target: { value: '  First. ' },
    })
    fireEvent.change(screen.getByLabelText('What happens next?'), { target: { value: 'Second.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
    expect(onSteer).toHaveBeenCalledExactlyOnceWith({
      wedge: 'quiz_answer',
      instruction: "Grade the captain's answers.",
      answers: [
        { question_id: 'q1', text: 'First.' },
        { question_id: 'q2', text: 'Second.' },
      ],
    })
  })

  it('shows each neutral verdict and the grading waypoint citations', () => {
    const grading: components['schemas']['GradingWaypoint'] = {
      ...waypoint,
      verdicts: [
        { result: 'passed', explanation: 'Correct sequence.' },
        { result: 'partial', explanation: 'One step is missing.' },
        { result: 'failed', explanation: 'The premise differs.' },
      ],
    }
    render(createElement(WaypointPanel, { sessionId: 'session', waypoint: grading }))
    expect(screen.getAllByText('graded by the model')).toHaveLength(3)
    for (const label of ['Passed', 'Partial', 'Failed']) {
      expect(screen.getByText(label, { exact: false })).toBeTruthy()
    }
    expect(screen.getByRole('heading', { name: 'Cited passages' })).toBeTruthy()
    const label = [...document.querySelectorAll('.doc-refs code')].find(
      (code) => code.textContent === '§intro ¶1–2',
    )
    expect(label?.querySelector('.num')?.textContent).toBe('1–2')
  })

  it('submits the explanation from the reading panel', () => {
    const onSteer = vi.fn()
    render(
      createElement(WaypointPanel, { sessionId: 'session', waypoint, onSteer, explainBack: true }),
    )
    const field = screen.getByRole('textbox', { name: 'Explain it back' })
    expect(field.getAttribute('placeholder')).toBe('Walk through how it works, step by step.')
    expect(document.activeElement).toBe(field)
    fireEvent.change(field, { target: { value: '  The process begins here.  ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
    expect(onSteer).toHaveBeenCalledExactlyOnceWith({
      wedge: 'explain_back',
      instruction: 'The process begins here.',
    })
  })
})

describe('document top bar', () => {
  it('shows a link title and host, a disabled read-only command control and the map toggle', () => {
    const onToggleKnowledgeMap = vi.fn()
    render(
      createElement(TopBar, {
        document: { title: 'Field notes', host: 'example.com' },
        knowledgeMapOpen: true,
        onToggleKnowledgeMap,
        children: createElement(RemoteBadge),
      }),
    )
    expect(screen.getByText('Field notes')).toBeTruthy()
    expect(screen.getByText('· example.com')).toBeTruthy()
    expect(
      screen.getByRole<HTMLButtonElement>('button', {
        name: 'Read-only. No commands in document sessions',
      }).disabled,
    ).toBe(true)
    expect(screen.queryByText('Shared')).toBeNull()
    expect(screen.getByText('Gemini')).toBeTruthy()
    const toggle = screen.getByRole('button', { name: 'Knowledge map' })
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    fireEvent.click(toggle)
    expect(onToggleKnowledgeMap).toHaveBeenCalledOnce()
  })

  it('shows an upload filename and puts the repo map toggle in the same slot', () => {
    const onToggleKnowledgeMap = vi.fn()
    const { rerender } = render(
      createElement(TopBar, {
        document: { title: 'paper.pdf' },
        onToggleKnowledgeMap,
      }),
    )
    expect(screen.getByText('paper.pdf')).toBeTruthy()
    rerender(
      createElement(TopBar, {
        crumb: createElement(RepoCrumb, {
          repo: 'fixture/public',
          sha: '123456789',
          branch: 'main',
        }),
        onToggleKnowledgeMap,
      }),
    )
    expect(screen.getByText('fixture/public')).toBeTruthy()
    expect(
      screen.getByRole('button', { name: 'Knowledge map' }).getAttribute('aria-expanded'),
    ).toBe('false')
    expect(screen.queryByRole('button', { name: /Read-only/ })).toBeNull()
  })
})
