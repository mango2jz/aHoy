import { useRef, type KeyboardEvent, type ReactElement } from 'react'
import { MODE_ORDER, type CommandMode } from '../settings/use-settings'

const LABEL: Record<CommandMode, string> = { read_only: 'Read-only', safe: 'Safe', auto: 'Auto' }
const HINT: Record<CommandMode, string> = {
  read_only: 'No shell. Only list_dir, read_file and search.',
  safe: 'Allowlisted commands run. Others are blocked and logged; the step continues.',
  auto: 'Every command runs without a gate. The badge turns red.',
}

export const NO_COMMANDS_TIP = 'No commands in document sessions'

/** The triangle that always accompanies Auto (DESIGN.md: Auto is never red alone). */
export function AutoGlyph(): ReactElement {
  return (
    <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M8 2.2 14 13.4H2Z" />
    </svg>
  )
}

/** The next mode in Read-only -> Safe -> Auto -> Read-only order. */
export function nextMode(m: CommandMode): CommandMode {
  return MODE_ORDER[(MODE_ORDER.indexOf(m) + 1) % MODE_ORDER.length]!
}

/**
 * The command-mode switch: a segmented radio group (arrow keys move and select, Tab leaves).
 * `disabledReason` is set for document sessions, which have no shell.
 */
export function ModeSwitch({
  mode,
  onChange,
  disabledReason,
}: {
  mode: CommandMode
  onChange: (m: CommandMode) => void
  disabledReason?: string
}): ReactElement {
  const refs = useRef(new Map<CommandMode, HTMLButtonElement>())
  const disabled = disabledReason !== undefined

  function onKey(e: KeyboardEvent<HTMLDivElement>): void {
    const dir =
      e.key === 'ArrowRight' || e.key === 'ArrowDown'
        ? 1
        : e.key === 'ArrowLeft' || e.key === 'ArrowUp'
          ? -1
          : 0
    if (dir === 0 || disabled) return
    e.preventDefault()
    const to = MODE_ORDER[(MODE_ORDER.indexOf(mode) + dir + MODE_ORDER.length) % MODE_ORDER.length]!
    onChange(to)
    refs.current.get(to)?.focus()
  }

  return (
    <div className="modes" title={disabledReason}>
      <span className="lab" id="mode-lab">
        Commands
      </span>
      <div
        className={`seg${mode === 'auto' ? ' is-auto' : ''}`}
        role="radiogroup"
        aria-labelledby="mode-lab"
        aria-disabled={disabled || undefined}
        onKeyDown={onKey}
      >
        {MODE_ORDER.map((m) => (
          <button
            key={m}
            ref={(el) => {
              if (el) refs.current.set(m, el)
            }}
            type="button"
            role="radio"
            className={m === 'auto' ? 'auto' : undefined}
            aria-checked={mode === m}
            tabIndex={mode === m ? 0 : -1}
            disabled={disabled}
            title={disabled ? undefined : HINT[m]}
            onClick={() => onChange(m)}
          >
            {m === 'auto' ? <AutoGlyph /> : null}
            {LABEL[m]}
          </button>
        ))}
      </div>
      <kbd>Shift+Tab</kbd>
    </div>
  )
}
