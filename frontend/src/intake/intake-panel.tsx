import { useEffect, useState, type ReactElement } from 'react'
import { api, ApiError, limitMessage } from '../api/client'
import type { components } from '../api/schema'
import type { Failure } from '../panel/failure-notice'
import './intake.css'

type Intake = components['schemas']['Intake']
type IntakeIn = components['schemas']['IntakeIn']
type Claim = components['schemas']['ClaimOut']
type Mark = components['schemas']['IntakeMarkIn']['mark']
type Added = components['schemas']['AddedClaimIn']
type Draft = { text: string; mark?: Mark | undefined }
const MARKS: Mark[] = ['known', 'unsure', 'unknown']

export function submitIntake(
  id: string,
  body?: IntakeIn,
): Promise<components['schemas']['IntakeStepOut']> {
  return api.post('/api/sessions/{id}/intake', { path: { id }, ...(body ? { body } : {}) })
}

export function retryIntakeStep(
  id: string,
  stage: 'intake' | 'overview',
): Promise<components['schemas']['IntakeStepOut']> {
  return api.post(
    stage === 'intake' ? '/api/sessions/{id}/intake/retry' : '/api/sessions/{id}/overview/retry',
    { path: { id } },
  )
}

export function intakeBody(marks: Record<string, Mark>, drafts: Draft[], goal: string): IntakeIn {
  return {
    marks: Object.entries(marks).map(([claim_id, mark]) => ({ claim_id, mark })),
    added: drafts.flatMap((draft): Added[] =>
      draft.text.trim() && draft.mark ? [{ text: draft.text.trim(), mark: draft.mark }] : [],
    ),
    ...(goal.trim() ? { goal: goal.trim() } : {}),
  }
}

const INTAKE_REASONS: Record<string, string> = {
  intake_conflict: 'Intake was already submitted, perhaps in another tab. Reload the page.',
  invalid_intake: 'Some marks or claims were not accepted. Check them and try again.',
  session_not_ready: 'The session is not ready yet. Try again in a moment.',
  step_not_retryable: 'This step can no longer be retried. Reload the page.',
  intake_not_submitted: 'Submit Intake first; the Overview starts after it.',
  already_handled: 'This step was already retried or dismissed. Reload the page.',
}

export function actionError(error: unknown, fallback: string): string {
  const reason = error instanceof ApiError ? error.reason : undefined
  return (
    limitMessage(error) ??
    (reason ? (INTAKE_REASONS[reason] ?? reason.replaceAll('_', ' ')) : undefined) ??
    fallback
  )
}

/** The marks with `claimId` set to `mark`, or dropped when `mark` is undefined (un-marked). */
function withMark(
  marks: Record<string, Mark>,
  claimId: string,
  mark: Mark | undefined,
): Record<string, Mark> {
  const next: Record<string, Mark> = {}
  for (const [key, value] of Object.entries(marks)) if (key !== claimId) next[key] = value
  if (mark) next[claimId] = mark
  return next
}

function MarkControl({
  label,
  mark,
  choose,
}: {
  label: string
  mark?: Mark | undefined
  /** Called with undefined when the pressed mark is pressed again (un-marked). */
  choose: (value: Mark | undefined) => void
}): ReactElement {
  return (
    <div className="seg intake-marks" role="group" aria-label={label}>
      {MARKS.map((value) => (
        <button
          key={value}
          type="button"
          aria-pressed={value === mark}
          onClick={() => choose(value === mark ? undefined : value)}
        >
          {value[0]?.toUpperCase()}
          {value.slice(1)}
        </button>
      ))}
    </div>
  )
}

export function IntakePanel({
  id,
  nodeId,
  intake,
  editable,
  submitted,
  onStarted,
}: {
  id: string
  nodeId: string
  intake: Intake
  editable: boolean
  submitted: boolean
  onStarted: (stepId: string) => void
}): ReactElement {
  const [candidates, setCandidates] = useState<Claim[] | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [marks, setMarks] = useState<Record<string, Mark>>({})
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [goal, setGoal] = useState('')
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!editable) return
    let live = true
    api
      .get('/api/sessions/{id}/claims', { path: { id }, query: { node_id: nodeId } })
      .then((claims) => {
        if (live)
          setCandidates(
            claims
              .filter(
                (claim) => claim.origin_node_id === nodeId && claim.origin === 'intake_candidate',
              )
              .sort((a, b) => a.alias_no - b.alias_no),
          )
      })
      .catch(() => {
        if (live) setLoadFailed(true)
      })
    return () => {
      live = false
    }
  }, [id, nodeId, editable, attempt])

  const candidateIdsReady =
    candidates?.length === intake.claims.length &&
    candidates.every((claim, index) => claim.text === intake.claims[index]?.text)

  async function submit(skip: boolean): Promise<void> {
    if (busy || sent || !editable || (!skip && !candidateIdsReady)) return
    setBusy(true)
    setError('')
    try {
      const step = await submitIntake(id, skip ? undefined : intakeBody(marks, drafts, goal))
      setSent(true)
      onStarted(step.step_id)
    } catch (err) {
      setError(actionError(err, 'Could not submit Intake.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel-body intake-panel" aria-label="Intake">
      <h1>{intake.title}</h1>
      <p className="prose">{intake.summary}</p>
      {submitted || sent ? (
        <p role="status" className="quiet">
          Intake submitted.
        </p>
      ) : null}
      <form
        onSubmit={(event) => {
          event.preventDefault()
          void submit(false)
        }}
      >
        <fieldset disabled={busy || sent || !editable}>
          <div className="intake-body">
            <ul>
              {intake.claims.map((claim, index) => {
                const candidate = candidateIdsReady ? candidates[index] : undefined
                return (
                  <li key={index}>
                    <div>{claim.text}</div>
                    {claim.load_bearing ? <span className="load-bearing">Load-bearing</span> : null}
                    {editable && candidate ? (
                      <MarkControl
                        label={claim.text}
                        mark={marks[candidate.id]}
                        choose={(mark) =>
                          setMarks((previous) => withMark(previous, candidate.id, mark))
                        }
                      />
                    ) : null}
                  </li>
                )
              })}
              {drafts.map((draft, index) =>
                editable ? (
                  <li key={`added-${index}`}>
                    <label htmlFor={`added-claim-${index}`}>
                      Claim <span className="num">{index + 1}</span>
                    </label>
                    <input
                      id={`added-claim-${index}`}
                      className="input"
                      maxLength={300}
                      value={draft.text}
                      placeholder="A cache reuses results from earlier requests."
                      required={draft.mark !== undefined}
                      onChange={(event) =>
                        setDrafts(
                          drafts.map((item, i) =>
                            i === index ? { ...item, text: event.target.value } : item,
                          ),
                        )
                      }
                    />
                    <MarkControl
                      label={draft.text || 'Added claim'}
                      mark={draft.mark}
                      choose={(mark) =>
                        setDrafts(drafts.map((item, i) => (i === index ? { ...item, mark } : item)))
                      }
                    />
                    <button
                      type="button"
                      className="link"
                      onClick={() => setDrafts(drafts.filter((_, i) => i !== index))}
                    >
                      Remove claim
                    </button>
                  </li>
                ) : null,
              )}
            </ul>
            {editable ? (
              <>
                {loadFailed || (candidates !== null && !candidateIdsReady) ? (
                  <p role="alert" className="err-text">
                    Could not match the intake claims.{' '}
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        setCandidates(null)
                        setLoadFailed(false)
                        setAttempt(attempt + 1)
                      }}
                    >
                      Reload claims
                    </button>
                  </p>
                ) : null}
                <button
                  type="button"
                  className="link"
                  disabled={!candidateIdsReady || drafts.length >= 10}
                  onClick={() => setDrafts([...drafts, { text: '' }])}
                >
                  Add a claim
                </button>
                <label className="field">
                  Goal
                  <input
                    className="input"
                    maxLength={300}
                    value={goal}
                    onChange={(event) => setGoal(event.target.value)}
                  />
                </label>
              </>
            ) : null}
          </div>
          {editable ? (
            <>
              <div className="actions">
                <button
                  className="btn"
                  disabled={
                    !candidateIdsReady || drafts.some((draft) => draft.text.trim() && !draft.mark)
                  }
                >
                  Start
                </button>
                <button type="button" className="btn quiet" onClick={() => void submit(true)}>
                  Skip
                </button>
              </div>
            </>
          ) : null}
        </fieldset>
      </form>
      {error ? (
        <p role="alert" className="err-text">
          {error}
        </p>
      ) : null}
    </section>
  )
}

export function IntakeFailure({
  id,
  failure,
  owner,
  onRetried,
  onDismissed,
}: {
  id: string
  failure: Failure
  owner: boolean
  onRetried: (id: string) => void
  onDismissed: () => void
}): ReactElement {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const { step, time, iso } = failure
  const stage = step.wedge === 'intake' ? 'intake' : 'overview'

  async function act(retry: boolean): Promise<void> {
    setBusy(true)
    setError('')
    try {
      if (retry) onRetried((await retryIntakeStep(id, stage)).step_id)
      else {
        await api.post('/api/sessions/{id}/steps/{step_id}/dismiss', {
          path: { id, step_id: step.id },
        })
        onDismissed()
      }
    } catch (err) {
      setError(actionError(err, 'Could not update the step.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="failure-notice" aria-label="Step failed">
      <p className="failure-head">
        <strong>
          <span aria-hidden="true">! </span>Step failed
        </strong>
        {time ? (
          <time className="num" dateTime={iso}>
            {time}
          </time>
        ) : null}
      </p>
      <p>
        {stage === 'intake' ? 'Intake' : 'Overview'}: {step.error ?? 'Something went wrong.'}
      </p>
      {owner ? (
        <div className="notice-actions">
          <button type="button" className="link" disabled={busy} onClick={() => void act(true)}>
            Retry
          </button>
          <button type="button" className="link" disabled={busy} onClick={() => void act(false)}>
            Dismiss
          </button>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="err-text">
          {error}
        </p>
      ) : null}
    </section>
  )
}
