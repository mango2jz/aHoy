import { useId, useState, type CSSProperties, type FormEvent } from 'react'
import type { components } from '../api/schema'
import { EXPLAIN_BACK_PLACEHOLDER, steerBody, type SteerChoice } from '../wheel/wedges'

type QuizQuestion = components['schemas']['QuizQuestion']
type QuizAnswer = components['schemas']['QuizAnswer']

const answerBox: CSSProperties = {
  display: 'block',
  height: 'auto',
  fontSize: 'var(--fs-body)',
  marginBlock: 'var(--sp-xs) var(--sp-md)',
  outlineOffset: 'var(--focus-offset)',
  padding: 'var(--sp-sm)',
  resize: 'vertical',
}

export function QuizForm({
  questions,
  onSteer,
}: {
  questions: QuizQuestion[]
  onSteer?: ((body: SteerChoice) => void) | undefined
}) {
  const id = useId()
  const [empty, setEmpty] = useState(false)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const answers: QuizAnswer[] = questions.flatMap(({ id: question_id }) => {
      const text = String(form.get(question_id) ?? '').trim()
      return text ? [{ question_id, text }] : []
    })
    setEmpty(answers.length === 0)
    if (answers.length) {
      onSteer?.({ wedge: 'quiz_answer', instruction: "Grade the captain's answers.", answers })
    }
  }

  return (
    <section aria-labelledby={id}>
      <h2 id={id}>Quiz</h2>
      <form onSubmit={submit} onChange={() => setEmpty(false)}>
        {questions.map((question) => (
          <label
            key={question.id}
            style={{
              display: 'block',
              borderTop: '1px solid var(--rule)',
              paddingTop: 'var(--sp-sm)',
            }}
          >
            {question.question}
            {onSteer ? (
              <textarea
                className="input"
                style={answerBox}
                name={question.id}
                rows={3}
                maxLength={2000}
              />
            ) : null}
          </label>
        ))}
        {onSteer ? (
          <button type="submit" className="btn small">
            Submit
          </button>
        ) : null}
        {empty ? <p role="alert">Answer at least one question.</p> : null}
      </form>
    </section>
  )
}

export function ExplainBackForm({ onSteer }: { onSteer: (body: SteerChoice) => void }) {
  const [empty, setEmpty] = useState(false)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const text = String(new FormData(event.currentTarget).get('explanation') ?? '').trim()
    setEmpty(!text)
    if (text) onSteer(steerBody({ kind: 'explain_back', text }))
  }

  return (
    <form onSubmit={submit} onChange={() => setEmpty(false)}>
      <label>
        Explain it back
        <textarea
          className="input"
          style={answerBox}
          name="explanation"
          placeholder={EXPLAIN_BACK_PLACEHOLDER}
          rows={4}
          maxLength={2000}
          autoFocus
        />
      </label>
      <button type="submit" className="btn small">
        Submit
      </button>
      {empty ? <p role="alert">Write your explanation first.</p> : null}
    </form>
  )
}
