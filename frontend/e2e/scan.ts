import { appendFileSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { SCAN_DIR } from './env.ts'

export function record(file: string, header: string, payload: Buffer | string): void {
  mkdirSync(SCAN_DIR, { recursive: true })
  const body = typeof payload === 'string' ? Buffer.from(payload) : payload
  appendFileSync(
    join(SCAN_DIR, file),
    Buffer.concat([Buffer.from(`=== ${header}\n`), body, Buffer.from('\n')]),
  )
}

const seen = new Set<string>()

function recordCookie(name: string, value: string, url: string): void {
  if (value.length < 16 || seen.has(value)) return
  seen.add(value)
  appendFileSync(join(SCAN_DIR, 'cookies.jsonl'), `${JSON.stringify({ name, value, url })}\n`)
}

export function recordJar(cookies: { name: string; value: string; domain: string }[]): void {
  for (const c of cookies) recordCookie(c.name, c.value, `jar:${c.domain}`)
}

export function recordSetCookies(headers: { name: string; value: string }[], url: string): void {
  for (const h of headers) {
    if (h.name.toLowerCase() !== 'set-cookie') continue
    for (const line of h.value.split('\n')) {
      const pair = line.split(';', 1)[0] ?? ''
      const eq = pair.indexOf('=')
      const value = eq < 0 ? '' : pair.slice(eq + 1).trim()
      recordCookie(pair.slice(0, eq).trim(), value, url)
    }
  }
}

export function headerText(headers: { name: string; value: string }[]): string {
  return headers
    .filter((h) => h.name.toLowerCase() !== 'set-cookie')
    .map((h) => `${h.name}: ${h.value}`)
    .join('\n')
}
