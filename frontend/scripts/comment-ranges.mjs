import { readFileSync } from 'node:fs'
import ts from 'typescript'

function kindFor(file) {
  if (file.endsWith('.tsx')) return ts.ScriptKind.TSX
  if (file.endsWith('.ts') || file.endsWith('.mts')) return ts.ScriptKind.TS
  if (file.endsWith('.jsx')) return ts.ScriptKind.JSX
  return ts.ScriptKind.JS
}

function commentRanges(file) {
  const text = readFileSync(file, 'utf8')
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, kindFor(file))
  const seen = new Map()
  const add = (ranges) => {
    for (const r of ranges ?? []) seen.set(r.pos, r)
  }
  const visit = (node) => {
    add(ts.getLeadingCommentRanges(text, node.pos))
    add(ts.getTrailingCommentRanges(text, node.end))
    for (const child of node.getChildren(source)) visit(child)
  }
  visit(source)
  return [...seen.values()]
    .sort((a, b) => a.pos - b.pos)
    .map((r) => {
      const { line } = source.getLineAndCharacterOfPosition(r.pos)
      return { pos: r.pos, end: r.end, line: line + 1, text: text.slice(r.pos, r.end) }
    })
}

const out = {}
for (const file of process.argv.slice(2)) out[file] = commentRanges(file)
process.stdout.write(JSON.stringify(out))
