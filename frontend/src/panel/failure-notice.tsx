import { useState, type ReactElement } from 'react'
import { api, ApiError, limitMessage, type ResponseBody } from '../api/client'
import { visibleFailures, type GraphNode } from '../graph/to-elements'
import { formatTime } from './path'

export type StepOut = ResponseBody<'/api/sessions/{id}', 'get'>['steps'][number]

/** A failed step shown as a notice on its anchor (DESIGN.md "Failure Notice"). */
export interface Failure {
  step: StepOut
  /** The stored parent when drawn, else its nearest drawn ancestor (root for Intake). */
  anchor: string
  /** The error node's time, when the step has one. */
  time: string
  /** The same time as ISO 8601, for the `datetime` attribute. */
  iso: string
  /** Why Retry is not offered, or null when it is (spec/steering.md "Failure notice"). */
  noRetry: string | null
}

const NO_RETRY_WEDGES = new Set(['intake', 'overview', 'quiz_answer'])

/**
 * The notices to show, oldest first: the same failures the canvas counts as "N failed"
 * (`visibleFailures`), with their time and whether Retry is offered.
 */
export function failureNotices(steps: readonly StepOut[], nodes: GraphNode[]): Failure[] {
  return visibleFailures(steps, nodes).map(({ step, anchorId }) => {
    const parent = nodes.find((n) => n.id === step.parent_node_id)
    const errorNode = nodes.find((n) => n.step_id === step.id && n.kind === 'error')
    return {
      step,
      anchor: anchorId,
      time: errorNode ? formatTime(errorNode.created_at) : '',
      iso: errorNode?.created_at ?? '',
      noRetry: NO_RETRY_WEDGES.has(step.wedge)
        ? "Retry isn't available for this kind of step."
        : parent?.kind !== 'waypoint'
          ? "Retry isn't available: this step did not start from a waypoint."
          : null,
    }
  })
}

function actionError(e: unknown, verb: string): string {
  const limit = limitMessage(e)
  if (limit) return limit
  if (!(e instanceof ApiError)) return `Couldn't ${verb}: the server can't be reached.`
  switch (e.reason) {
    case 'retry_unsupported':
      return "Couldn't retry: this step can't be retried."
    case 'not_failed':
      return `Couldn't ${verb}: the step did not fail.`
    default:
      return `Couldn't ${verb}: ${e.reason ?? `error ${e.status}`}.`
  }
}

function FailureNotice({
  sessionId,
  failure,
  owner,
  onRetried,
  onDismissed,
  onRefetch,
}: {
  sessionId: string
  failure: Failure
  owner: boolean
  onRetried: (failedStepId: string, newStepId: string, parentId: string | null) => void
  onDismissed: (stepId: string) => void
  onRefetch: () => void
}): ReactElement {
  const { step, time, iso, noRetry } = failure
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const path = { id: sessionId, step_id: step.id }

  const run = (verb: string, call: () => Promise<void>): void => {
    if (busy) return
    setBusy(true)
    setError(null)
    call()
      .catch((e: unknown) => {
        // Retried or dismissed elsewhere (another tab): the refetch drops the notice.
        if (e instanceof ApiError && e.status === 409 && e.reason === 'already_handled') {
          onRefetch()
          return
        }
        setError(actionError(e, verb))
      })
      .finally(() => setBusy(false))
  }

  return (
    <div className="failure-notice" role="group" aria-label="Step failed">
      <p className="failure-head">
        <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M8 3v6m0 3v.5" />
        </svg>
        <strong>Step failed</strong>
        {time ? (
          <time className="num" dateTime={iso}>
            {time}
          </time>
        ) : null}
      </p>
      <p>{step.error ?? 'Something went wrong.'}</p>
      {owner ? (
        <div className="notice-actions">
          {noRetry ? (
            <span className="quiet">{noRetry}</span>
          ) : (
            <button
              type="button"
              className="link"
              disabled={busy}
              onClick={() =>
                run('retry', () =>
                  api
                    .post('/api/sessions/{id}/steps/{step_id}/retry', { path })
                    .then((r) => onRetried(step.id, r.step_id, step.parent_node_id)),
                )
              }
            >
              Retry
            </button>
          )}
          <button
            type="button"
            className="link"
            disabled={busy}
            onClick={() =>
              run('dismiss', () =>
                api
                  .post('/api/sessions/{id}/steps/{step_id}/dismiss', { path })
                  .then(() => onDismissed(step.id)),
              )
            }
          >
            Dismiss
          </button>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="err-text">
          {error}
        </p>
      ) : null}
    </div>
  )
}

/** The notices of one anchor, stacked oldest first, at the top of its reading panel. */
export function FailureNotices({
  sessionId,
  failures,
  owner,
  onRetried,
  onDismissed,
  onRefetch,
}: {
  sessionId: string
  failures: Failure[]
  owner: boolean
  onRetried: (failedStepId: string, newStepId: string, parentId: string | null) => void
  onDismissed: (stepId: string) => void
  onRefetch: () => void
}): ReactElement | null {
  if (failures.length === 0) return null
  return (
    <div className="failure-notices">
      {failures.map((f) => (
        <FailureNotice
          key={f.step.id}
          sessionId={sessionId}
          failure={f}
          owner={owner}
          onRetried={onRetried}
          onDismissed={onDismissed}
          onRefetch={onRefetch}
        />
      ))}
    </div>
  )
}
