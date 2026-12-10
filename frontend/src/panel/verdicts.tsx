import { useId } from 'react'
import type { components } from '../api/schema'
import { Markdown } from '../app/markdown'

type ClaimVerdict = components['schemas']['ClaimVerdict']

const MARK: Record<ClaimVerdict['result'], [string, string]> = {
  passed: ['✓', 'Passed'],
  partial: ['–', 'Partial'],
  failed: ['×', 'Failed'],
}

export function Verdicts({ verdicts }: { verdicts: ClaimVerdict[] }) {
  const id = useId()
  return (
    <section aria-labelledby={id}>
      <h2 id={id}>Verdicts</h2>
      <ul className="kp" style={{ listStyle: 'none', padding: 0 }}>
        {verdicts.map((verdict, index) => {
          const [glyph, label] = MARK[verdict.result]
          return (
            <li
              key={index}
              style={{ borderTop: '1px solid var(--rule)', paddingBlock: 'var(--sp-xs)' }}
            >
              <span style={{ fontWeight: 650 }}>
                <span aria-hidden="true">{glyph}</span> {label}
              </span>{' '}
              <span style={{ color: 'var(--ink-3)', fontSize: 'var(--fs-caption)' }}>
                graded by the model
              </span>
              <Markdown text={verdict.explanation} />
            </li>
          )
        })}
      </ul>
    </section>
  )
}
