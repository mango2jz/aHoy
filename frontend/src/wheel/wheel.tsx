import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import {
  SLOTS,
  angleToIndex,
  angleToSlot,
  exploreRing,
  firstRing,
  steerBody,
  type Direction,
  type NextMove,
  type SteerChoice,
  type Slot,
  type Wedge,
} from './wedges'
import './wheel.css'

export interface WheelProps {
  center: { x: number; y: number }
  nextMoves: NextMove[]
  /** Distinct exact commands blocked in the node's step; empty hides Allow blocked… */
  blockedCommands: string[]
  openedBy: 'pointer' | 'keyboard'
  onChoose(body: SteerChoice): void
  onCancel(): void
  nodeLabel: string
  /** The node's step number, shown in the steering line under the dial. */
  stepNumber?: number | undefined
}

const R_OUT = 172
const R_IN = 48
const RING_IN = 180
const RING_OUT = 260
const RING_STEP = 36
const SVG_HALF = 300
const REST_MS = 250
const MOVE_MIN = 6
const LABEL_MAX = 18
const HINT_DEFAULT = ['Drag toward a direction and release.', 'Esc or the centre cancels.']

type Active = { kind: 'slot'; slot: Slot } | { kind: 'dir'; index: number }
type Hit = Active | 'explore-edge' | null

const SLOT_DEG: Record<Slot, number> = {
  N: 0,
  NE: 45,
  E: 90,
  SE: 135,
  S: 180,
  SW: 225,
  W: 270,
  NW: 315,
}

const f = (n: number) => Math.round(n * 100) / 100
const pol = (r: number, deg: number): [number, number] => [
  r * Math.sin((deg * Math.PI) / 180),
  -r * Math.cos((deg * Math.PI) / 180),
]

/** Annular sector, coordinates relative to the dial centre. */
function sector(rIn: number, rOut: number, a0: number, a1: number): string {
  const [x0, y0] = pol(rOut, a0)
  const [x1, y1] = pol(rOut, a1)
  const [x2, y2] = pol(rIn, a1)
  const [x3, y3] = pol(rIn, a0)
  return `M${f(x0)},${f(y0)} A${rOut},${rOut} 0 0 1 ${f(x1)},${f(y1)} L${f(x2)},${f(y2)} A${rIn},${rIn} 0 0 0 ${f(x3)},${f(y3)} Z`
}

function ellipsize(s: string): string {
  return s.length > LABEL_MAX ? `${s.slice(0, LABEL_MAX - 1).trimEnd()}…` : s
}

function clampCenter(c: { x: number; y: number }, hasRing: boolean) {
  const pad = hasRing ? RING_OUT + 12 : R_OUT + 8
  const w = typeof window === 'undefined' ? 1440 : window.innerWidth
  const h = typeof window === 'undefined' ? 900 : window.innerHeight
  return {
    x: Math.min(Math.max(c.x, pad), Math.max(pad, w - pad)),
    y: Math.min(Math.max(c.y, pad), Math.max(pad, h - pad - 56)),
  }
}

const sameActive = (a: Active | null, b: Active | null) =>
  a === b ||
  (a !== null && b !== null && a.kind === b.kind && JSON.stringify(a) === JSON.stringify(b))

export function Wheel({
  center,
  nextMoves,
  blockedCommands,
  openedBy,
  onChoose,
  onCancel,
  nodeLabel,
  stepNumber,
}: WheelProps) {
  const uid = useId().replace(/:/g, '')
  const dirs = useMemo(() => exploreRing(nextMoves), [nextMoves])
  const wedges = useMemo(
    () => firstRing({ hasDirections: dirs.length > 0, allowBlocked: blockedCommands.length > 0 }),
    [dirs.length, blockedCommands.length],
  )
  const bySlot = useMemo(() => new Map<Slot, Wedge>(wedges.map((w) => [w.slot, w])), [wedges])
  const selectable = useMemo(
    () => SLOTS.filter((s) => bySlot.has(s) && !bySlot.get(s)!.disabled),
    [bySlot],
  )
  const c = useMemo(() => clampCenter(center, dirs.length > 0), [center, dirs.length])

  const [active, setActive] = useState<Active | null>(
    openedBy === 'keyboard' ? { kind: 'slot', slot: 'N' } : null,
  )
  const [ringOpen, setRingOpen] = useState(false)
  const [custom, setCustom] = useState(false)
  const [customError, setCustomError] = useState(false)
  const [chooser, setChooser] = useState(false)
  const [chooserIdx, setChooserIdx] = useState(0)
  const [pointerDown, setPointerDown] = useState(openedBy === 'pointer')
  const [kbd, setKbd] = useState(openedBy === 'keyboard')
  const moved = useRef(false)
  const itemRefs = useRef(new Map<string, SVGGElement>())
  const inputRef = useRef<HTMLInputElement>(null)
  const chooserRefs = useRef(new Map<number, HTMLLIElement>())

  const ringStart = SLOT_DEG.NE - (dirs.length * RING_STEP) / 2

  const hit = useCallback(
    (clientX: number, clientY: number, ring: boolean): Hit => {
      const dx = clientX - c.x
      const dy = clientY - c.y
      const r = Math.hypot(dx, dy)
      if (ring && r >= RING_IN && r <= RING_OUT) {
        const rel = ((((Math.atan2(dx, -dy) * 180) / Math.PI - ringStart) % 360) + 360) % 360
        // angleToIndex over ten 36-degree arcs; only the first dirs.length are populated
        const i = angleToIndex(dx, dy, 360 / RING_STEP, ringStart)
        return rel < dirs.length * RING_STEP && i < dirs.length ? { kind: 'dir', index: i } : null
      }
      if (r < R_IN) return null
      if (r <= R_OUT) {
        const slot = angleToSlot(dx, dy, selectable, R_IN)
        return slot ? { kind: 'slot', slot } : null
      }
      if (r <= RING_OUT && bySlot.get('NE') && !bySlot.get('NE')!.disabled) {
        return angleToSlot(dx, dy, ['NE'], R_OUT) === 'NE' ? 'explore-edge' : null
      }
      return null
    },
    [c, ringStart, dirs.length, selectable, bySlot],
  )

  const activate = useCallback(
    (a: Active, viaKeyboard: boolean) => {
      if (a.kind === 'dir') {
        const d = dirs[a.index]
        if (d) onChoose(steerBody({ kind: 'direction', d }))
        return
      }
      const w = bySlot.get(a.slot)
      if (!w || w.disabled) return
      if (w.kind === 'fixed') {
        onChoose(
          steerBody({ kind: 'fixed', id: w.id as 'deeper' | 'zoom_out' | 'show_code' | 'simpler' }),
        )
      } else if (w.kind === 'ring') {
        setRingOpen(true)
        if (viaKeyboard) setActive({ kind: 'dir', index: 0 })
      } else if (w.kind === 'text') {
        setCustom(true)
        setCustomError(false)
      } else if (blockedCommands.length === 1) {
        onChoose(steerBody({ kind: 'allow', command: blockedCommands[0]! }))
      } else if (blockedCommands.length > 1) {
        setChooser(true)
        setChooserIdx(0)
      }
    },
    [bySlot, dirs, onChoose, blockedCommands],
  )

  // Pointer mode: the hold's pointer is still down.
  useEffect(() => {
    if (!pointerDown) return
    const move = (e: MouseEvent) => {
      if (Math.hypot(e.clientX - center.x, e.clientY - center.y) >= MOVE_MIN) moved.current = true
      const h = hit(e.clientX, e.clientY, ringOpen)
      if (h === 'explore-edge') {
        setRingOpen(true)
        setActive({ kind: 'slot', slot: 'NE' })
        return
      }
      if (h?.kind === 'slot' && h.slot !== 'NE') setRingOpen(false)
      setActive((prev) => (sameActive(prev, h) ? prev : h))
    }
    const up = (e: MouseEvent) => {
      setPointerDown(false)
      if (!moved.current && Math.hypot(e.clientX - center.x, e.clientY - center.y) < MOVE_MIN) {
        onCancel()
        return
      }
      const h = hit(e.clientX, e.clientY, ringOpen)
      if (h === 'explore-edge' || (h?.kind === 'slot' && h.slot === 'NE')) {
        setRingOpen(true)
        setActive({ kind: 'slot', slot: 'NE' })
      } else if (h) activate(h, false)
      else onCancel()
    }
    const cancel = () => onCancel()
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
    }
  }, [pointerDown, hit, ringOpen, activate, onCancel, center])

  // Resting on Explore… opens the outer ring.
  const onExplore = active?.kind === 'slot' && active.slot === 'NE' && !bySlot.get('NE')?.disabled
  useEffect(() => {
    if (!pointerDown || !onExplore || ringOpen) return
    const t = setTimeout(() => setRingOpen(true), REST_MS)
    return () => clearTimeout(t)
  }, [pointerDown, onExplore, ringOpen])

  // Click outside the dial cancels.
  useEffect(() => {
    if (pointerDown) return
    const down = (e: Event) => {
      const t = e.target
      if (!(t instanceof Element) || !t.closest('[data-wheel-hit]')) onCancel()
    }
    window.addEventListener('pointerdown', down)
    return () => window.removeEventListener('pointerdown', down)
  }, [pointerDown, onCancel])

  // Keyboard: roving focus, Esc one level at a time.
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        if (chooser) {
          setChooser(false)
          setActive({ kind: 'slot', slot: 'W' })
          setKbd(true)
        } else if (custom) {
          setCustom(false)
          setActive({ kind: 'slot', slot: 'SW' })
          setKbd(true)
        } else if (ringOpen) {
          setRingOpen(false)
          setActive({ kind: 'slot', slot: 'NE' })
          setKbd(true)
        } else onCancel()
        return
      }
      if (custom) return
      if (chooser) {
        const n = blockedCommands.length
        if (n === 0) {
          setChooser(false)
          return
        }
        if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
          e.preventDefault()
          setChooserIdx((i) => (i + 1) % n)
        } else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
          e.preventDefault()
          setChooserIdx((i) => (i - 1 + n) % n)
        } else if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          // A held key never picks a command.
          const command = blockedCommands[chooserIdx]
          if (!e.repeat && command !== undefined) onChoose(steerBody({ kind: 'allow', command }))
        }
        return
      }
      const arrow = ['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp'].indexOf(e.key)
      if (arrow >= 0) {
        e.preventDefault()
        const step = arrow < 2 ? 1 : -1
        setKbd(true)
        if (active?.kind === 'dir') {
          const n = dirs.length
          setActive({ kind: 'dir', index: (active.index + step + n) % n })
        } else {
          const cur = active?.kind === 'slot' ? selectable.indexOf(active.slot) : -1
          const next = cur < 0 ? 0 : (cur + step + selectable.length) % selectable.length
          const slot = selectable[next]
          if (slot) {
            setRingOpen(false)
            setActive({ kind: 'slot', slot })
          }
        }
      } else if ((e.key === 'Enter' || e.key === ' ') && active) {
        e.preventDefault()
        // A held key (e.g. the Space that opened the wheel) never picks a wedge.
        if (e.repeat) return
        setKbd(true)
        activate(active, true)
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [
    custom,
    chooser,
    chooserIdx,
    blockedCommands,
    ringOpen,
    active,
    dirs.length,
    selectable,
    activate,
    onChoose,
    onCancel,
  ])

  const activeKey = active
    ? active.kind === 'slot'
      ? `slot:${active.slot}`
      : `dir:${active.index}`
    : null
  useEffect(() => {
    if (kbd && activeKey && !custom && !chooser) itemRefs.current.get(activeKey)?.focus()
  }, [kbd, activeKey, custom, chooser, ringOpen])
  useEffect(() => {
    if (chooser) chooserRefs.current.get(chooserIdx)?.focus()
  }, [chooser, chooserIdx])

  const submitCustom = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const text = inputRef.current?.value.trim() ?? ''
    if (text === '') {
      setCustomError(true)
      return
    }
    onChoose(steerBody({ kind: 'custom', text }))
  }

  const reg = (key: string) => (el: SVGGElement | null) => {
    if (el) itemRefs.current.set(key, el)
    else itemRefs.current.delete(key)
  }
  const isActive = (a: Active) => sameActive(active, a)
  const tab = (a: Active, fallback: boolean) => ((active ? isActive(a) : fallback) ? 0 : -1)
  const hover = (a: Active) => ({
    onPointerEnter: () => {
      if (a.kind === 'slot' && a.slot !== 'NE') setRingOpen(false)
      setActive(a)
    },
    onPointerLeave: () => setActive((p) => (sameActive(p, a) ? null : p)),
  })

  const activeDir: Direction | undefined = active?.kind === 'dir' ? dirs[active.index] : undefined
  const onAllow = active?.kind === 'slot' && active.slot === 'W' && blockedCommands.length > 0
  const hintLines: ReactNode[] = activeDir
    ? [activeDir.instruction]
    : onAllow
      ? blockedCommands.length === 1
        ? [
            <>
              Runs once, exactly: <code className="wheel-cmd">{blockedCommands[0]}</code>
            </>,
          ]
        : [`Choose one of ${blockedCommands.length} blocked commands to run once.`]
      : HINT_DEFAULT

  const ringAngles = (i: number): [number, number] => [
    ringStart + i * RING_STEP,
    ringStart + (i + 1) * RING_STEP,
  ]

  return (
    <div className="wheel-root">
      <div
        className="wheel-menu"
        role="menu"
        aria-label={`Steering wheel for ${nodeLabel}`}
        style={{
          left: c.x - SVG_HALF,
          top: c.y - SVG_HALF,
          width: SVG_HALF * 2,
          height: SVG_HALF * 2,
        }}
      >
        <svg
          width={SVG_HALF * 2}
          height={SVG_HALF * 2}
          viewBox={`${-SVG_HALF} ${-SVG_HALF} ${SVG_HALF * 2} ${SVG_HALF * 2}`}
        >
          <defs>
            <filter id={`lift-${uid}`} x="-30%" y="-30%" width="160%" height="170%">
              <feDropShadow className="wheel-shadow-a" dx="0" dy="8" stdDeviation="7" result="a" />
              <feDropShadow
                className="wheel-shadow-b"
                in="SourceGraphic"
                dx="0"
                dy="1"
                stdDeviation="0.6"
                result="b"
              />
              <feMerge>
                <feMergeNode in="a" />
                <feMergeNode in="b" />
              </feMerge>
            </filter>
          </defs>
          <g filter={`url(#lift-${uid})`} aria-hidden="true">
            <circle className="wheel-face" r={R_OUT} />
            {ringOpen &&
              dirs.map((d, i) => {
                const [a0, a1] = ringAngles(i)
                return (
                  <path
                    key={d.index}
                    className="wheel-face"
                    d={sector(RING_IN, RING_OUT, a0, a1)}
                  />
                )
              })}
          </g>
          {SLOTS.map((slot) => {
            const w = bySlot.get(slot)
            const a = SLOT_DEG[slot]
            const d = sector(R_IN, R_OUT, a - 22.5, a + 22.5)
            if (!w) {
              return (
                <path
                  key={slot}
                  className="wheel-wedge wheel-wedge-empty"
                  d={d}
                  aria-hidden="true"
                  data-slot={slot}
                />
              )
            }
            const lines = w.label.length > 11 ? w.label.split(' ') : [w.label]
            const [lx, ly] = pol(112, a)
            const me: Active = { kind: 'slot', slot }
            return (
              <g
                key={slot}
                ref={reg(`slot:${slot}`)}
                role="menuitem"
                aria-label={w.label}
                aria-disabled={w.disabled}
                tabIndex={w.disabled ? undefined : tab(me, slot === selectable[0])}
                className={`wheel-item${isActive(me) && !w.disabled ? ' is-active' : ''}`}
                data-wheel-hit=""
                data-slot={slot}
                onClick={() => !w.disabled && activate(me, false)}
                {...(w.disabled ? {} : hover(me))}
              >
                <path className="wheel-wedge" d={d} />
                <text className="wheel-label">
                  {lines.map((l, i) => (
                    <tspan
                      key={l}
                      x={f(lx)}
                      y={f(ly - ((lines.length - 1) * 15) / 2 + 4.5 + i * 15)}
                    >
                      {l}
                    </tspan>
                  ))}
                </text>
              </g>
            )
          })}
          {SLOTS.map((slot) => {
            const [x0, y0] = pol(R_IN, SLOT_DEG[slot] - 22.5)
            const [x1, y1] = pol(R_OUT, SLOT_DEG[slot] - 22.5)
            return (
              <line
                key={slot}
                className="wheel-sep"
                x1={f(x0)}
                y1={f(y0)}
                x2={f(x1)}
                y2={f(y1)}
                aria-hidden="true"
              />
            )
          })}
          <g data-wheel-hit="" aria-hidden="true" onClick={onCancel}>
            <circle className="wheel-hub" r={R_IN} />
            <circle className="wheel-hub-dot" cy={-15} r={6} />
            <text className="wheel-hub-caption">
              <tspan x={0} y={6}>
                Release here
              </tspan>
              <tspan x={0} y={19}>
                to cancel
              </tspan>
            </text>
          </g>
          {ringOpen && (
            <g className="wheel-ring">
              <path
                id={`cap-${uid}`}
                d={`M${pol(RING_OUT + 8, ringStart)
                  .map(f)
                  .join(',')} A${RING_OUT + 8},${RING_OUT + 8} 0 ${dirs.length > 2 ? 1 : 0} 1 ${pol(
                  RING_OUT + 8,
                  ringStart + dirs.length * RING_STEP,
                )
                  .map(f)
                  .join(',')}`}
                fill="none"
                aria-hidden="true"
              />
              <text className="wheel-ring-caption" aria-hidden="true">
                <textPath href={`#cap-${uid}`} startOffset="50%" textAnchor="middle">
                  Proposed by the crew for this waypoint
                </textPath>
              </text>
              {dirs.map((dir, i) => {
                const [a0, a1] = ringAngles(i)
                const [lx, ly] = pol((RING_IN + RING_OUT) / 2, (a0 + a1) / 2)
                const [sx0, sy0] = pol(RING_IN, a0)
                const [sx1, sy1] = pol(RING_OUT, a0)
                const me: Active = { kind: 'dir', index: i }
                return (
                  <g key={dir.index}>
                    <g
                      ref={reg(`dir:${i}`)}
                      role="menuitem"
                      aria-label={dir.label}
                      tabIndex={tab(me, false)}
                      className={`wheel-item${isActive(me) ? ' is-active' : ''}`}
                      data-wheel-hit=""
                      data-direction={i}
                      onClick={() => activate(me, false)}
                      {...hover(me)}
                    >
                      <path className="wheel-wedge" d={sector(RING_IN, RING_OUT, a0, a1)} />
                      <text className="wheel-label" x={f(lx)} y={f(ly + 4)}>
                        {ellipsize(dir.label)}
                      </text>
                    </g>
                    <line
                      className="wheel-sep"
                      x1={f(sx0)}
                      y1={f(sy0)}
                      x2={f(sx1)}
                      y2={f(sy1)}
                      aria-hidden="true"
                    />
                  </g>
                )
              })}
              {dirs.length > 0 &&
                (() => {
                  const [ex0, ey0] = pol(RING_IN, ringStart + dirs.length * RING_STEP)
                  const [ex1, ey1] = pol(RING_OUT, ringStart + dirs.length * RING_STEP)
                  return (
                    <line
                      className="wheel-sep"
                      x1={f(ex0)}
                      y1={f(ey0)}
                      x2={f(ex1)}
                      y2={f(ey1)}
                      aria-hidden="true"
                    />
                  )
                })()}
            </g>
          )}
        </svg>
      </div>
      {chooser ? (
        <div
          className="wheel-chooser"
          data-wheel-hit=""
          style={{ left: c.x - 170, top: c.y + R_OUT + 14 }}
        >
          <p id={`choose-${uid}`}>
            Run one blocked command, once. Up and Down choose, Enter runs, Esc cancels.
          </p>
          <ul role="menu" aria-labelledby={`choose-${uid}`}>
            {blockedCommands.map((cmd, i) => (
              <li
                key={cmd}
                ref={(el) => {
                  if (el) chooserRefs.current.set(i, el)
                  else chooserRefs.current.delete(i)
                }}
                role="menuitem"
                tabIndex={i === chooserIdx ? 0 : -1}
                className={`wheel-cmd${i === chooserIdx ? ' is-active' : ''}`}
                onClick={() => onChoose(steerBody({ kind: 'allow', command: cmd }))}
                onPointerEnter={() => setChooserIdx(i)}
              >
                {cmd}
              </li>
            ))}
          </ul>
        </div>
      ) : custom ? (
        <form
          className="wheel-custom"
          data-wheel-hit=""
          style={{ left: c.x - 170, top: c.y + R_OUT + 14 }}
          onSubmit={submitCustom}
        >
          <label htmlFor={`custom-${uid}`}>Your instruction</label>
          <input
            id={`custom-${uid}`}
            ref={inputRef}
            type="text"
            maxLength={2000}
            autoFocus
            autoComplete="off"
            aria-invalid={customError}
            aria-describedby={customError ? `custom-err-${uid}` : undefined}
            onChange={() => setCustomError(false)}
          />
          {customError && (
            <span id={`custom-err-${uid}`} role="alert">
              Write an instruction first.
            </span>
          )}
        </form>
      ) : (
        <div className="wheel-hint" style={{ left: c.x - 170, top: c.y + R_OUT + 14 }}>
          <p className="wheel-hint-a">
            Steering{' '}
            {stepNumber !== undefined ? (
              <span className="num wheel-hint-num">{stepNumber}</span>
            ) : null}
            {stepNumber !== undefined ? ' · ' : ''}
            {nodeLabel}
          </p>
          <div role="status">
            {hintLines.map((l, i) => (
              <p key={i}>{l}</p>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
