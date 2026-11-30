import type { ReactElement } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'

// Model output and repo content are untrusted: no raw HTML (no rehype-raw, skipHtml),
// react-markdown's default urlTransform drops javascript:/data:/vbscript: URLs, links
// never hand over the opener, and images are never fetched (the CSP blocks them anyway).
const components: Components = {
  a({ href, children }) {
    return (
      <a href={href} target="_blank" rel="noopener noreferrer nofollow">
        {children}
      </a>
    )
  },
  img({ src, alt }) {
    const label = alt && alt.length > 0 ? alt : 'image'
    return typeof src === 'string' && src !== '' ? (
      <a href={src} target="_blank" rel="noopener noreferrer nofollow">
        {label}
      </a>
    ) : (
      <span>{label}</span>
    )
  },
}

export function Markdown({ text }: { text: string }): ReactElement {
  return (
    <div className="markdown">
      <ReactMarkdown skipHtml components={components}>
        {text}
      </ReactMarkdown>
    </div>
  )
}
