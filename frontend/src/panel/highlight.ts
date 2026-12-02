// Fine-grained shiki: core + JS regex engine + one theme, grammars loaded on demand.
import {
  createCssVariablesTheme,
  createHighlighterCore,
  type HighlighterCore,
  type ThemedToken,
} from 'shiki/core'
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript'

type Loader = () => Promise<{ default: unknown }>

const LANGS: Record<string, { id: string; load: Loader }> = {
  ts: { id: 'typescript', load: () => import('shiki/langs/typescript.mjs') },
  tsx: { id: 'tsx', load: () => import('shiki/langs/tsx.mjs') },
  js: { id: 'javascript', load: () => import('shiki/langs/javascript.mjs') },
  mjs: { id: 'javascript', load: () => import('shiki/langs/javascript.mjs') },
  cjs: { id: 'javascript', load: () => import('shiki/langs/javascript.mjs') },
  jsx: { id: 'jsx', load: () => import('shiki/langs/jsx.mjs') },
  py: { id: 'python', load: () => import('shiki/langs/python.mjs') },
  json: { id: 'json', load: () => import('shiki/langs/json.mjs') },
  md: { id: 'markdown', load: () => import('shiki/langs/markdown.mjs') },
  css: { id: 'css', load: () => import('shiki/langs/css.mjs') },
  html: { id: 'html', load: () => import('shiki/langs/html.mjs') },
  yml: { id: 'yaml', load: () => import('shiki/langs/yaml.mjs') },
  yaml: { id: 'yaml', load: () => import('shiki/langs/yaml.mjs') },
  toml: { id: 'toml', load: () => import('shiki/langs/toml.mjs') },
  sh: { id: 'shellscript', load: () => import('shiki/langs/shellscript.mjs') },
  rs: { id: 'rust', load: () => import('shiki/langs/rust.mjs') },
  go: { id: 'go', load: () => import('shiki/langs/go.mjs') },
  java: { id: 'java', load: () => import('shiki/langs/java.mjs') },
  sql: { id: 'sql', load: () => import('shiki/langs/sql.mjs') },
  c: { id: 'c', load: () => import('shiki/langs/c.mjs') },
  h: { id: 'c', load: () => import('shiki/langs/c.mjs') },
  cpp: { id: 'cpp', load: () => import('shiki/langs/cpp.mjs') },
}

const THEME = createCssVariablesTheme({ name: 'ahoy', variablePrefix: '--shiki-' })

let highlighter: Promise<HighlighterCore> | null = null

function getHighlighter(): Promise<HighlighterCore> {
  highlighter ??= (async () => {
    // Token colors are CSS variables (--shiki-*), set from the DESIGN.md syntax tokens in app.css.
    return createHighlighterCore({
      themes: [THEME],
      langs: [],
      engine: createJavaScriptRegexEngine(),
    })
  })()
  return highlighter
}

export function languageFor(path: string): string | null {
  const ext = path.split('/').pop()?.split('.').pop()?.toLowerCase() ?? ''
  return LANGS[ext]?.id ?? null
}

/** Tokens per line, or null for unknown languages (render plain). Never throws. */
export async function tokenize(code: string, path: string): Promise<ThemedToken[][] | null> {
  const ext = path.split('/').pop()?.split('.').pop()?.toLowerCase() ?? ''
  const entry = LANGS[ext]
  if (!entry) return null
  try {
    const h = await getHighlighter()
    await h.loadLanguage((await entry.load()).default as never)
    return h.codeToTokens(code, { lang: entry.id, theme: 'ahoy' }).tokens
  } catch {
    return null
  }
}
