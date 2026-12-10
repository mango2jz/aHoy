// Cytoscape styles for the session chart, built from the DESIGN.md tokens.
// Cytoscape cannot read CSS variables and cannot parse oklch(), so the tokens are read once from
// :root and converted to rgb() here.
import type { StylesheetJsonBlock } from 'cytoscape'

export const TOKEN_NAMES = ['chart', 'ink', 'ink-3', 'ink-4', 'ink-5', 'route', 'slate'] as const
export type TokenName = (typeof TOKEN_NAMES)[number]
export type ChartTokens = Record<TokenName, string> & { sans: string; mono: string }

/** Fallback used when :root has no token (tests, SSR). Mirrors src/app/tokens.css; keep in sync. */
export const FALLBACK: ChartTokens = {
  chart: 'oklch(97.2% 0.006 232)',
  ink: 'oklch(24% 0.028 258)',
  'ink-3': 'oklch(49% 0.018 258)',
  'ink-4': 'oklch(72% 0.012 258)',
  'ink-5': 'oklch(82% 0.01 258)',
  route: 'oklch(47% 0.165 260)',
  slate: 'oklch(60% 0.012 258)',
  sans: "'Atkinson Hyperlegible Next', ui-sans-serif, system-ui, sans-serif",
  mono: "'Atkinson Hyperlegible Mono', ui-monospace, Menlo, monospace",
}

/** Read the tokens once from :root. */
export function readTokens(): ChartTokens {
  const out: ChartTokens = { ...FALLBACK }
  if (typeof document === 'undefined') return out
  const cs = getComputedStyle(document.documentElement)
  for (const k of [...TOKEN_NAMES, 'sans', 'mono'] as const) {
    const v = cs.getPropertyValue(`--${k}`).trim()
    if (v) out[k] = v
  }
  return out
}

const OKLCH = /^oklch\(\s*([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\s*\)$/

/** oklch(...) to rgb(...); anything else (rgb, hex, names) passes through. */
export function toRgb(css: string): string {
  const m = OKLCH.exec(css.trim())
  if (!m) return css
  const L = parseFloat(m[1]!) / (m[2] ? 100 : 1)
  const C = parseFloat(m[3]!)
  const h = (parseFloat(m[4]!) * Math.PI) / 180
  const a = C * Math.cos(h)
  const b = C * Math.sin(h)
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const mm = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  const lin = [
    4.0767416621 * l - 3.3077115913 * mm + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * mm - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * mm + 1.707614701 * s,
  ]
  const ch = lin.map((v) => {
    const c = Math.min(1, Math.max(0, v))
    const g = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055
    return Math.round(g * 255)
  })
  return `rgb(${ch.join(',')})`
}

export const LABEL_FONT_SIZE = 12.5
export const LABEL_LINE_HEIGHT = 16
export const LABEL_HALO = 4

export function buildStyle(tokens: ChartTokens = readTokens()): StylesheetJsonBlock[] {
  const c = Object.fromEntries(TOKEN_NAMES.map((k) => [k, toRgb(tokens[k])])) as Record<
    TokenName,
    string
  >
  return [
    {
      selector: 'node',
      style: {
        'background-color': c['ink-4'],
        'border-width': 2,
        'border-color': c.chart,
        width: 'data(size)',
        height: 'data(size)',
        label: 'data(canvasLabel)',
        // Cytoscape accepts double quotes around font family names.
        'font-family': tokens.sans.replaceAll("'", '"'),
        'font-size': LABEL_FONT_SIZE,
        'line-height': LABEL_LINE_HEIGHT / LABEL_FONT_SIZE,
        'font-weight': 400,
        color: c['ink-3'],
        'text-wrap': 'wrap',
        'text-max-width': '140px',
        'text-valign': 'bottom',
        'text-margin-y': 5,
        'text-outline-width': LABEL_HALO,
        'text-outline-color': c.chart,
        'text-outline-opacity': 1,
        'min-zoomed-font-size': 0,
      },
    },
    { selector: 'node.waypoint', style: { 'text-justification': 'left' } },
    { selector: 'node.intake', style: { shape: 'diamond' } },
    {
      selector: 'node.root',
      style: {
        'outline-width': 1.2,
        // Cytoscape adds the 2px border and 1.2px outline to the ring's diameter.
        'outline-offset': 6.8,
        'outline-color': c.route,
        'outline-opacity': 0.55,
      },
    },
    // On route.
    {
      selector: 'node.route',
      style: { 'background-color': c.route, color: c.ink, 'font-weight': 600 },
    },
    // The current node and the one being dragged draw (with their labels) above the rest.
    { selector: 'node.current', style: { 'font-weight': 700, 'z-index': 20 } },
    { selector: 'node:grabbed', style: { 'z-index': 30 } },
    // No Cytoscape press box: the hold ring is the only press feedback (DESIGN.md "Hold ring").
    { selector: 'node:active', style: { 'overlay-opacity': 0 } },
    // Running or queued step.
    {
      selector: 'node.pulse',
      style: {
        'outline-width': 2,
        'outline-offset': 3,
        'outline-color': c.route,
        'outline-opacity': 0.5,
      },
    },
    {
      selector: 'node.queued',
      style: {
        'outline-width': 1.4,
        'outline-offset': 3,
        'outline-color': c.slate,
        'outline-opacity': 1,
      },
    },
    // Branches.
    {
      selector: 'edge',
      style: { width: 1, 'line-color': c['ink-5'], 'curve-style': 'straight' },
    },
    { selector: 'edge.route', style: { width: 1.6, 'line-color': c.route, opacity: 1 } },
  ]
}
