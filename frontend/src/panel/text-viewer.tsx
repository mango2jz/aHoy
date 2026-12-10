import { useEffect, useRef, useState, type ReactElement, type Ref } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'
import '../session/text-viewer.css'

export type DocRef = components['schemas']['DocRef']
type DocumentText = components['schemas']['DocumentOut']
type Paragraph = components['schemas']['Paragraph']

const graphemes = new Intl.Segmenter()
const fold = (text: string): string =>
  text.normalize('NFKC').toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ')

function quoteRange(text: string, quote: string): [number, number] | null {
  if (!quote.trim()) return null
  const exact = text.indexOf(quote)
  if (exact >= 0) return [exact, exact + quote.length]

  // Match the extractor's normalized spacing while keeping offsets into the original text.
  const starts: number[] = []
  const ends: number[] = []
  let normalized = ''
  for (const { segment, index } of graphemes.segment(text)) {
    const part = fold(segment).replace(/\s+/gu, ' ')
    if (part === ' ' && normalized.endsWith(' ')) {
      ends[ends.length - 1] = index + segment.length
      continue
    }
    normalized += part
    for (let i = 0; i < part.length; i++) {
      starts.push(index)
      ends.push(index + segment.length)
    }
  }
  const needle = fold(quote).replace(/\s+/gu, ' ').trim()
  const match = normalized.indexOf(needle)
  const start = starts[match]
  const end = ends[match + needle.length - 1]
  return match >= 0 && start !== undefined && end !== undefined ? [start, end] : null
}

export function quoteHighlights(
  paragraphs: Paragraph[],
  quote: string,
): (readonly [number, number] | null)[] {
  const range = quoteRange(paragraphs.map(({ text }) => text).join(' '), quote)
  let offset = 0
  return paragraphs.map(({ text }) => {
    const start = range ? Math.max(0, range[0] - offset) : 0
    const end = range ? Math.min(text.length, range[1] - offset) : 0
    offset += text.length + 1
    return start < end ? [start, end] : null
  })
}

export function DocumentPassage({
  document,
  citation,
  link,
  onClose,
  backRef,
}: {
  document: DocumentText
  citation: DocRef
  link: boolean
  onClose: () => void
  backRef?: Ref<HTMLButtonElement> | undefined
}): ReactElement {
  const anchor = useRef<HTMLParagraphElement>(null)
  const highlights = quoteHighlights(document.paragraphs, citation.quote)
  const first = highlights.findIndex(Boolean)
  const page = /^p(\d+)$/.exec(document.section)?.[1]
  const original = link && document.final_url ? URL.parse(document.final_url) : null

  useEffect(() => {
    anchor.current?.scrollIntoView?.({ block: 'nearest' })
  }, [])

  return (
    <section className="panel-body text-viewer" aria-label="Document text">
      <button ref={backRef} type="button" className="link" onClick={onClose}>
        Back to waypoint
      </button>
      <h2>
        {page ? (
          <>
            Page <span className="num">{page}</span>
          </>
        ) : (
          document.title
        )}
      </h2>
      {original && ['http:', 'https:'].includes(original.protocol) ? (
        <a
          className="link original"
          href={document.final_url ?? undefined}
          target="_blank"
          rel="noopener noreferrer nofollow"
        >
          Open original
        </a>
      ) : null}
      {document.paragraphs.map(({ n, text }, index) => {
        const range = highlights[index]
        return (
          <p key={n} ref={index === (first < 0 ? 0 : first) ? anchor : undefined}>
            <span className="num paragraph-anchor" data-cited={range !== null}>
              {page ? `p. ${page} ` : ''}¶{n}
            </span>{' '}
            {range ? (
              <>
                {text.slice(0, range[0])}
                <mark>{text.slice(...range)}</mark>
                {text.slice(range[1])}
              </>
            ) : (
              text
            )}
          </p>
        )
      })}
      {document.truncated ? <p className="quiet">The returned passage was shortened.</p> : null}
    </section>
  )
}

export function TextViewer({
  id,
  citation,
  link,
  onClose,
}: {
  id: string
  citation: DocRef
  link: boolean
  onClose: () => void
}): ReactElement {
  const [document, setDocument] = useState<DocumentText | null>(null)
  const [failed, setFailed] = useState(false)
  const back = useRef<HTMLButtonElement>(null)

  // Focus Back on open, and again when the loaded passage replaces the loading view (its
  // Back button is a new element; focus would otherwise fall to the body). Focus the user
  // moved elsewhere meanwhile is left alone.
  useEffect(() => {
    const active = globalThis.document.activeElement
    if (!document || active === null || active === globalThis.document.body) back.current?.focus()
  }, [document])

  useEffect(() => {
    let live = true
    api
      .get('/api/sessions/{id}/document', {
        path: { id },
        query: { section: citation.section_id, start: citation.start_par, end: citation.end_par },
      })
      .then((result) => {
        if (live) setDocument(result)
      })
      .catch(() => {
        if (live) setFailed(true)
      })
    return () => {
      live = false
    }
  }, [id, citation])

  return document ? (
    <DocumentPassage
      document={document}
      citation={citation}
      link={link}
      onClose={onClose}
      backRef={back}
    />
  ) : (
    <section className="panel-body text-viewer" aria-label="Document text">
      <button ref={back} type="button" className="link" onClick={onClose}>
        Back to waypoint
      </button>
      {failed ? (
        <p role="alert" className="err-text">
          Could not load the cited passage.
        </p>
      ) : (
        <p role="status">Loading passage…</p>
      )}
    </section>
  )
}
