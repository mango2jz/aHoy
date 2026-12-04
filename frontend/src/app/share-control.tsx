import { useEffect, useState, type ReactElement } from 'react'

/**
 * The owner's "Shared" switch (main.html top bar). When on, the session URL and a Copy button
 * follow it. `onToggle` resolves once the server has answered; a rejection shows an inline error.
 */
export function ShareControl({
  sessionId,
  shared,
  onToggle,
}: {
  sessionId: string
  shared: boolean
  onToggle: (next: boolean) => Promise<void>
}): ReactElement {
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const [copied, setCopied] = useState<'idle' | 'copied' | 'failed'>('idle')
  const url = `${window.location.origin}/s/${encodeURIComponent(sessionId)}`

  function toggle(): void {
    setBusy(true)
    setFailed(false)
    onToggle(!shared)
      .catch(() => setFailed(true))
      .finally(() => setBusy(false))
  }

  useEffect(() => {
    if (copied !== 'copied') return
    const t = setTimeout(() => setCopied('idle'), 2000)
    return () => clearTimeout(t)
  }, [copied])

  function copy(): void {
    const clip = navigator.clipboard as Clipboard | undefined
    if (!clip) {
      setCopied('failed')
      return
    }
    clip
      .writeText(url)
      .then(() => setCopied('copied'))
      .catch(() => setCopied('failed'))
  }

  return (
    <span className="share">
      <span id="share-lab">Shared</span>
      <button
        type="button"
        className="switch"
        role="switch"
        aria-checked={shared}
        aria-labelledby="share-lab"
        disabled={busy}
        title={
          shared
            ? 'On: signed-in people with the link who can read the repo can view this session.'
            : 'Off: only you can open this session.'
        }
        onClick={toggle}
      >
        <span className="knob" />
      </button>
      {shared ? (
        <>
          <code className="share-url" aria-label="Session URL">
            {url}
          </code>
          <button type="button" className="btn quiet small" onClick={copy}>
            {copied === 'copied' ? 'Copied' : 'Copy'}
          </button>
        </>
      ) : null}
      {copied === 'failed' ? (
        <span role="alert" className="err-text">
          Couldn&apos;t copy.
        </span>
      ) : null}
      {failed ? (
        <span role="alert" className="err-text">
          Couldn&apos;t change sharing.
        </span>
      ) : null}
    </span>
  )
}
