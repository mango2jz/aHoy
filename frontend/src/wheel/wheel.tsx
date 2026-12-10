import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import {
  SLOTS,
  angleToSlot,
  exploreRing,
  firstRing,
  learnRing,
  EXPLAIN_BACK_PLACEHOLDER,
  steerBody,
  type Ring,
  type SourceKind,
  type NextMove,
  type SteerChoice,
  type Slot,
  type Wedge,
} from './wedges'
import {
  R_IN,
  R_OUT,
  RING_IN,
  RING_OUT,
  RING_START,
  RING_STEP,
  SLOT_DEG,
  SLOT_LABEL_R,
  SLOT_LINE_H,
  SVG_HALF,
  clampWheelCenter,
  f,
  pol,
  ringAngles,
  ringLabelBox,
  sector,
  slotLabelLines,
} from './geometry'
import './wheel.css'

export interface WheelProps {
  center: { x: number; y: number }
  nextMoves: NextMove[]
  /** Distinct exact commands blocked in the node's step; empty hides Allow blocked… */
  blockedCommands: string[]
  sourceKind?: SourceKind
  onExplainBack?: () => void
  openedBy: 'pointer' | 'keyboard'
  onChoose(body: SteerChoice): void
  onCancel(): void
  nodeLabel: string
  /** The node's step number, shown in the steering line under the dial. */
  stepNumber?: number | undefined
}

const REST_MS = 250
const MOVE_MIN = 6
const HINT_DEFAULT = ['Drag toward a direction and release.', 'Esc or the centre cancels.']

type Active = { kind: 'slot'; slot: Slot } | { kind: 'dir'; index: number }

function clampCenter(c: { x: number; y: number }) {
  const stage = typeof document === 'undefined' ? null : document.querySelector('.graph-stage')
  const r = stage?.getBoundingClientRect()
  const bounds =
    r && r.width > 0 && r.height > 0
      ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom }
      : {
          left: 0,
          top: 0,
          right: typeof window === 'undefined' ? 1440 : window.innerWidth,
          bottom: typeof window === 'undefined' ? 900 : window.innerHeight,
        }
  return clampWheelCenter(c, bounds)
}

const sameActive = (a: Active | null, b: Active | null) =>
  a === b ||
  (a !== null && b !== null && a.kind === b.kind && JSON.stringify(a) === JSON.stringify(b))

export function Wheel({
  center,
  nextMoves,
  blockedCommands,
  sourceKind = 'github_repo',
  onExplainBack,
  openedBy,
  onChoose,
  onCancel,
  nodeLabel,
  stepNumber,
}: WheelProps) {
  const uid = useId().replace(/:/g, '')
  const dirs = useMemo(() => exploreRing(nextMoves), [nextMoves])
  const wedges = useMemo(
    () =>
      firstRing({
        hasDirections: dirs.length > 0,
        allowBlocked: blockedCommands.length > 0,
        sourceKind,
      }),
    [dirs.length, blockedCommands.length, sourceKind],
  )
  const bySlot = useMemo(() => new Map<Slot, Wedge>(wedges.map((w) => [w.slot, w])), [wedges])
  const selectable = useMemo(
    () => SLOTS.filter((s) => bySlot.has(s) && !bySlot.get(s)!.disabled),
    [bySlot],
  )
  const c = useMemo(() => clampCenter(center), [center])

  const [active, setActive] = useState<Active | null>(
    openedBy === 'keyboard' ? { kind: 'slot', slot: 'N' } : null,
  )
  const [ring, setRing] = useState<Ring | null>(null)
  const [custom, setCustom] = useState<'custom' | 'explain_back' | null>(null)
  const [customError, setCustomError] = useState(false)
  const [chooser, setChooser] = useState(false)
  const [chooserIdx, setChooserIdx] = useState(0)
  const [pointerDown, setPointerDown] = useState(openedBy === 'pointer')
  const [kbd, setKbd] = useState(openedBy === 'keyboard')
  const moved = useRef(false)
  const pointerReleased = useRef(false)
  const itemRefs = useRef(new Map<string, SVGGElement>())
  const inputRef = useRef<HTMLInputElement>(null)
  const chooserRefs = useRef(new Map<number, HTMLLIElement>())

  const outer = ring === 'learn' ? learnRing : dirs
  const outerCount = outer.length

  const hit = useCallback(
    (clientX: number, clientY: number): Active | null => {
      const dx = clientX - c.x
      const dy = clientY - c.y
      const r = Math.hypot(dx, dy)
      if (r > RING_OUT) return null
      if (ring && r > RING_IN) {
        const slot = angleToSlot(dx, dy, [...SLOTS], RING_IN)
        const index = slot === null ? -1 : SLOTS.indexOf(slot)
        return index >= 0 && index < outerCount ? { kind: 'dir', index } : null
      }
      const slot = angleToSlot(dx, dy, selectable, R_IN)
      if (!slot || (r > R_OUT && bySlot.get(slot)?.kind !== 'ring')) return null
      return { kind: 'slot', slot }
    },
    [c, ring, outerCount, selectable, bySlot],
  )

  const activate = useCallback(
    (a: Active, focusOuter: boolean) => {
      if (a.kind === 'dir') {
        if (ring === 'learn') {
          const action = learnRing[a.index]
          if (!action) return
          if (action.id === 'explain_back') {
            if (onExplainBack) onExplainBack()
            else setCustom('explain_back')
          } else onChoose(steerBody({ kind: 'fixed', id: action.id }))
        } else if (ring === 'explore') {
          const d = dirs[a.index]
          if (d) onChoose(steerBody({ kind: 'direction', d }))
        }
        return
      }
      const w = bySlot.get(a.slot)
      if (!w || w.disabled) return
      if (w.kind === 'fixed') {
        onChoose(steerBody({ kind: 'fixed', id: w.id }))
      } else if (w.kind === 'ring') {
        setRing(w.id)
        if (focusOuter) setActive({ kind: 'dir', index: 0 })
      } else if (w.kind === 'text') {
        setCustom('custom')
        setCustomError(false)
      } else if (blockedCommands.length === 1) {
        onChoose(steerBody({ kind: 'allow', command: blockedCommands[0]! }))
      } else if (blockedCommands.length > 1) {
        setChooser(true)
        setChooserIdx(0)
      }
    },
    [bySlot, dirs, ring, onChoose, onExplainBack, blockedCommands],
  )

  // Pointer mode: the hold's pointer is still down.
  useEffect(() => {
    if (!pointerDown) return
    const move = (e: MouseEvent) => {
      if (Math.hypot(e.clientX - center.x, e.clientY - center.y) >= MOVE_MIN) moved.current = true
      const h = hit(e.clientX, e.clientY)
      setActive((prev) => (sameActive(prev, h) ? prev : h))
    }
    const up = (e: MouseEvent) => {
      pointerReleased.current = true
      setPointerDown(false)
      if (!moved.current && Math.hypot(e.clientX - center.x, e.clientY - center.y) < MOVE_MIN) {
        onCancel()
        return
      }
      const h = hit(e.clientX, e.clientY)
      if (h) activate(h, false)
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
  }, [pointerDown, hit, activate, onCancel, center])

  const hoveredWedge = active?.kind === 'slot' ? bySlot.get(active.slot) : undefined
  useEffect(() => {
    if (!pointerDown || hoveredWedge?.kind !== 'ring' || hoveredWedge.id === ring) return
    const t = setTimeout(() => setRing(hoveredWedge.id), REST_MS)
    return () => clearTimeout(t)
  }, [pointerDown, hoveredWedge, ring])

  // Click outside the dial cancels.
  useEffect(() => {
    if (pointerDown) return
    const down = (e: Event) => {
      pointerReleased.current = false
      const t = e.target
      if (!(t instanceof Element) || !t.closest('[data-wheel-hit]')) onCancel()
    }
    window.addEventListener('pointerdown', down)
    return () => window.removeEventListener('pointerdown', down)
  }, [pointerDown, onCancel])

  // Keyboard: roving focus through the active ring.
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        if (chooser) {
          setChooser(false)
          setActive({ kind: 'slot', slot: 'W' })
          setKbd(true)
        } else if (custom) {
          setCustom(null)
          setActive(
            custom === 'explain_back' ? { kind: 'dir', index: 1 } : { kind: 'slot', slot: 'SW' },
          )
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
        if (ring) {
          const current = active?.kind === 'dir' ? active.index : step < 0 ? 0 : -1
          setActive({ kind: 'dir', index: (current + step + outerCount) % outerCount })
        } else {
          const cur = active?.kind === 'slot' ? selectable.indexOf(active.slot) : -1
          const next = cur < 0 ? 0 : (cur + step + selectable.length) % selectable.length
          const slot = selectable[next]
          if (slot) {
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
    ring,
    active,
    outerCount,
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
  }, [kbd, activeKey, custom, chooser, ring])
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
    if (custom) onChoose(steerBody({ kind: custom, text }))
  }

  const reg = (key: string) => (el: SVGGElement | null) => {
    if (el) itemRefs.current.set(key, el)
    else itemRefs.current.delete(key)
  }
  const isActive = (a: Active) => sameActive(active, a)
  const tab = (a: Active, fallback: boolean) => ((active ? isActive(a) : fallback) ? 0 : -1)
  const hover = (a: Active) => ({
    onPointerEnter: () => {
      if (!pointerDown && a.kind === 'slot' && bySlot.get(a.slot)?.id !== ring) setRing(null)
      setActive(a)
    },
    onPointerLeave: () => setActive((p) => (sameActive(p, a) ? null : p)),
  })

  const click = (a: Active, detail: number) => {
    if (!pointerDown && (!pointerReleased.current || detail === 0)) activate(a, false)
    pointerReleased.current = false
  }

  const activeDir = ring === 'explore' && active?.kind === 'dir' ? dirs[active.index] : undefined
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
        : [
            <>
              Choose one of <span className="num">{blockedCommands.length}</span> blocked commands
              to run once.
            </>,
          ]
      : HINT_DEFAULT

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
            {ring &&
              outer.map((_, i) => {
                const [a0, a1] = ringAngles(i)
                return <path key={i} className="wheel-face" d={sector(RING_IN, RING_OUT, a0, a1)} />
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
            const lines = slotLabelLines(w.label)
            const [lx, ly] = pol(SLOT_LABEL_R, a)
            const me: Active = { kind: 'slot', slot }
            return (
              <g
                key={slot}
                ref={reg(`slot:${slot}`)}
                role="menuitem"
                aria-label={w.label}
                aria-disabled={w.disabled}
                aria-haspopup={w.kind === 'ring' ? 'menu' : undefined}
                aria-expanded={w.kind === 'ring' ? ring === w.id : undefined}
                tabIndex={w.disabled ? undefined : tab(me, slot === selectable[0])}
                className={`wheel-item${isActive(me) && !w.disabled ? ' is-active' : ''}`}
                data-wheel-hit=""
                data-slot={slot}
                onClick={(event) => !w.disabled && click(me, event.detail)}
                {...(w.disabled ? {} : hover(me))}
              >
                <path className="wheel-wedge" d={d} />
                <text className="wheel-label">
                  {lines.map((l, i) => (
                    <tspan
                      key={l}
                      x={f(lx)}
                      y={f(ly - ((lines.length - 1) * SLOT_LINE_H) / 2 + 4.5 + i * SLOT_LINE_H)}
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
          {ring && (
            <g className="wheel-ring">
              {outer.map((dir, i) => {
                const [a0, a1] = ringAngles(i)
                const box = ringLabelBox(i)
                const [sx0, sy0] = pol(RING_IN, a0)
                const [sx1, sy1] = pol(RING_OUT, a0)
                const me: Active = { kind: 'dir', index: i }
                return (
                  <g key={i}>
                    <g
                      ref={reg(`dir:${i}`)}
                      role="menuitem"
                      aria-label={dir.label}
                      tabIndex={tab(me, false)}
                      className={`wheel-item${isActive(me) ? ' is-active' : ''}`}
                      data-wheel-hit=""
                      data-direction={i}
                      onClick={(event) => click(me, event.detail)}
                      {...hover(me)}
                    >
                      <path className="wheel-wedge" d={sector(RING_IN, RING_OUT, a0, a1)} />
                      <foreignObject x={f(box.x)} y={f(box.y)} width={box.w} height={box.h}>
                        <div className="wheel-outer-label">{dir.label}</div>
                      </foreignObject>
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
              {outerCount > 0 ? (
                <path
                  className="wheel-sep wheel-ring-edge"
                  d={(() => {
                    const [x0, y0] = pol(RING_IN, RING_START)
                    const [x1, y1] = pol(RING_IN, RING_START + outerCount * RING_STEP)
                    const large = outerCount * RING_STEP > 180 ? 1 : 0
                    return `M${f(x0)},${f(y0)} A${RING_IN},${RING_IN} 0 ${large} 1 ${f(x1)},${f(y1)}`
                  })()}
                  aria-hidden="true"
                />
              ) : null}
              {(() => {
                const [ex0, ey0] = pol(RING_IN, RING_START + outerCount * RING_STEP)
                const [ex1, ey1] = pol(RING_OUT, RING_START + outerCount * RING_STEP)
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
          style={{ left: c.x - 170, top: c.y + (ring ? RING_OUT : R_OUT) + 14 }}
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
          style={{ left: c.x - 170, top: c.y + (ring ? RING_OUT : R_OUT) + 14 }}
          onSubmit={submitCustom}
        >
          <label htmlFor={`custom-${uid}`}>
            {custom === 'explain_back' ? 'Explain it back' : 'Your instruction'}
          </label>
          <input
            id={`custom-${uid}`}
            ref={inputRef}
            type="text"
            maxLength={2000}
            placeholder={custom === 'explain_back' ? EXPLAIN_BACK_PLACEHOLDER : undefined}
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
        <div
          className="wheel-hint"
          style={{ left: c.x - 170, top: c.y + (ring ? RING_OUT : R_OUT) + 14 }}
        >
          <p className="wheel-hint-a">
            Steering{' '}
            {stepNumber !== undefined ? (
              <span className="num wheel-hint-num">{stepNumber}</span>
            ) : null}
            {stepNumber !== undefined ? ' · ' : ''}
            {nodeLabel}
          </p>
          {ring === 'explore' ? <p>Proposed by the crew for this waypoint</p> : null}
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
