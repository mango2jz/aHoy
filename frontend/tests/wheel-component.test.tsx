import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Wheel, type WheelProps } from '../src/wheel/wheel'

afterEach(cleanup)

const C = { x: 500, y: 400 }
const moves = [1, 2, 3, 4, 5, 6].map((i) => ({
  label: `Direction number ${i} is long`,
  instruction: `Full instruction ${i}`,
}))

function setup(over: Partial<WheelProps> = {}) {
  const onChoose = vi.fn()
  const onCancel = vi.fn()
  const utils = render(
    <Wheel
      center={C}
      nextMoves={moves}
      blockedCommands={[]}
      openedBy="keyboard"
      onChoose={onChoose}
      onCancel={onCancel}
      nodeLabel="How auth works"
      {...over}
    />,
  )
  return { onChoose, onCancel, ...utils }
}
const key = (k: string) => fireEvent.keyDown(document.activeElement ?? window, { key: k })
const ptr = (type: string, dx: number, dy: number) =>
  fireEvent(window, new MouseEvent(type, { clientX: C.x + dx, clientY: C.y + dy, bubbles: true }))

describe('Wheel', () => {
  it('shows the steering line with the step number under the dial', () => {
    const { container } = setup({ stepNumber: 4 })
    const line = container.querySelector('.wheel-hint-a')!
    expect(line.textContent).toBe('Steering 4 · How auth works')
    expect(line.querySelector('.num')?.textContent).toBe('4')
  })

  it('renders six fixed wedges, seven with allowBlocked, and no model text', () => {
    setup()
    expect(screen.getAllByRole('menuitem')).toHaveLength(6)
    expect(screen.queryByText(/Direction number/)).toBeNull()
    expect(screen.getByRole('menu', { name: 'Steering wheel for How auth works' })).toBeTruthy()
    cleanup()
    setup({ blockedCommands: ['ls; rm x'] })
    expect(screen.getAllByRole('menuitem')).toHaveLength(7)
  })

  it('leaves NW empty and disables Explore… without directions', () => {
    const { container, onChoose } = setup({ nextMoves: [] })
    expect(container.querySelector('[data-slot="NW"]')?.getAttribute('role')).toBeNull()
    const explore = screen.getByRole('menuitem', { name: 'Explore…' })
    expect(explore.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(explore)
    expect(screen.queryByText(/Proposed by the crew/)).toBeNull()
    expect(onChoose).not.toHaveBeenCalled()
  })

  it('keyboard: starts on N, arrows skip empty slots, Enter on Deeper chooses', () => {
    const { onChoose } = setup()
    expect(document.activeElement?.getAttribute('data-slot')).toBe('N')
    key('ArrowLeft')
    expect(document.activeElement?.getAttribute('data-slot')).toBe('SW')
    key('ArrowRight') // SW -> N: W and NW are skipped
    expect(document.activeElement?.getAttribute('data-slot')).toBe('N')
    key('ArrowRight')
    expect(document.activeElement?.getAttribute('data-slot')).toBe('NE')
    key('ArrowLeft')
    key('Enter')
    expect(onChoose).toHaveBeenCalledWith(expect.objectContaining({ wedge: 'deeper' }))
  })

  it('Explore… shows at most 5 directions; Enter on the 2nd sends explore; Esc steps back, then cancels', () => {
    const { onChoose, onCancel } = setup()
    key('ArrowRight')
    key('Enter')
    expect(
      screen.getAllByRole('menuitem').filter((e) => e.hasAttribute('data-direction')),
    ).toHaveLength(5)
    expect(screen.getByText('Proposed by the crew for this waypoint')).toBeTruthy()
    key('ArrowRight')
    expect(screen.getByRole('status').textContent).toBe('Full instruction 2')
    key('Escape')
    expect(screen.queryByText(/Direction number/)).toBeNull()
    expect(onCancel).not.toHaveBeenCalled()
    key('Escape')
    expect(onCancel).toHaveBeenCalledTimes(1)
    key('Enter')
    key('ArrowRight')
    key('Enter')
    expect(onChoose).toHaveBeenCalledWith({ wedge: 'explore', instruction: 'Full instruction 2' })
  })

  it('Custom…: refuses empty, submits trimmed text, Esc returns to the wheel', () => {
    const { onChoose, onCancel } = setup()
    key('ArrowLeft')
    key('Enter')
    const input = screen.getByLabelText('Your instruction') as HTMLInputElement
    expect(document.activeElement).toBe(input)
    fireEvent.change(input, { target: { value: '   ' } })
    fireEvent.submit(input.form!)
    expect(screen.getByRole('alert')).toBeTruthy()
    expect(onChoose).not.toHaveBeenCalled()
    key('Escape')
    expect(screen.queryByLabelText('Your instruction')).toBeNull()
    expect(onCancel).not.toHaveBeenCalled()
    key('Enter')
    const again = screen.getByLabelText('Your instruction') as HTMLInputElement
    fireEvent.change(again, { target: { value: '  why a cache?  ' } })
    fireEvent.submit(again.form!)
    expect(onChoose).toHaveBeenCalledWith({ wedge: 'custom', instruction: 'why a cache?' })
  })

  it('pointer: release on the hub cancels; release on a fixed wedge chooses', () => {
    const a = setup({ openedBy: 'pointer' })
    ptr('pointermove', 10, 10)
    ptr('pointerup', 10, 10)
    expect(a.onCancel).toHaveBeenCalledTimes(1)
    cleanup()
    const b = setup({ openedBy: 'pointer' })
    ptr('pointermove', 0, 110) // south
    ptr('pointerup', 0, 110)
    expect(b.onChoose).toHaveBeenCalledWith(expect.objectContaining({ wedge: 'zoom_out' }))
  })

  it('pointer: release on an empty slot cancels', () => {
    const { onCancel } = setup({ openedBy: 'pointer' })
    ptr('pointerup', -80, -80) // NW
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('pointer: crossing the Explore… edge opens the ring and releasing on a direction chooses it', () => {
    const { onChoose } = setup({ openedBy: 'pointer' })
    ptr('pointermove', 120, -120) // NE, r ~ 170
    ptr('pointermove', 140, -140) // r ~ 198, beyond R_OUT
    expect(screen.getAllByRole('menuitem').some((e) => e.hasAttribute('data-direction'))).toBe(true)
    // direction 2 of 5 spans 45 +/- 90 + 36..72 => -45+36 = -9..27 deg from top; use 10 deg at r 220
    const r = 220
    const deg = (10 * Math.PI) / 180
    ptr('pointermove', r * Math.sin(deg), -r * Math.cos(deg))
    expect(screen.getByRole('status').textContent).toBe('Full instruction 2')
    ptr('pointerup', r * Math.sin(deg), -r * Math.cos(deg))
    expect(onChoose).toHaveBeenCalledWith({ wedge: 'explore', instruction: 'Full instruction 2' })
  })

  it('pointer: resting 250 ms on Explore… opens the ring; release there keeps it open', () => {
    vi.useFakeTimers()
    try {
      const { onCancel, onChoose } = setup({ openedBy: 'pointer' })
      ptr('pointermove', 80, -80)
      expect(screen.queryByText(/Proposed by the crew/)).toBeNull()
      act(() => {
        vi.advanceTimersByTime(260)
      })
      expect(screen.getByText(/Proposed by the crew/)).toBeTruthy()
      ptr('pointerup', 80, -80)
      expect(onCancel).not.toHaveBeenCalled()
      expect(onChoose).not.toHaveBeenCalled()
      fireEvent.click(
        screen.getAllByRole('menuitem').find((e) => e.hasAttribute('data-direction'))!,
      )
      expect(onChoose).toHaveBeenCalledWith({ wedge: 'explore', instruction: 'Full instruction 1' })
    } finally {
      vi.useRealTimers()
    }
  })

  it('click outside cancels in click mode', () => {
    const { onCancel } = setup()
    fireEvent.pointerDown(document.body)
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('pointer: opened near a corner (clamped), an immediate release cancels', () => {
    const onCancel = vi.fn()
    const onChoose = vi.fn()
    render(
      <Wheel
        center={{ x: 5, y: 5 }}
        nextMoves={moves}
        blockedCommands={[]}
        openedBy="pointer"
        onChoose={onChoose}
        onCancel={onCancel}
        nodeLabel="n"
      />,
    )
    fireEvent(window, new MouseEvent('pointerup', { clientX: 5, clientY: 5, bubbles: true }))
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(onChoose).not.toHaveBeenCalled()
  })

  it('click mode: hovering another first-ring slot closes the Explore… ring', () => {
    setup()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Explore…' }))
    expect(screen.queryByText(/Proposed by the crew/)).not.toBeNull()
    fireEvent.pointerEnter(screen.getByRole('menuitem', { name: 'Deeper' }))
    expect(screen.queryByText(/Proposed by the crew/)).toBeNull()
  })

  describe('Allow blocked…', () => {
    const allow = {
      wedge: 'allow_blocked',
      instruction: 'Run the command the captain just allowed.',
    }
    it('one command: choosing the wedge sends it at once, unmodified, and the hint names it', () => {
      const cmd = 'ls; rm -rf x '
      const { onChoose } = setup({ blockedCommands: [cmd] })
      const w = screen.getByRole('menuitem', { name: 'Allow blocked…' })
      fireEvent.pointerEnter(w)
      expect(screen.getByRole('status').textContent).toContain(cmd)
      fireEvent.click(w)
      expect(onChoose).toHaveBeenCalledTimes(1)
      expect(onChoose).toHaveBeenCalledWith({ ...allow, allow_command: cmd })
    })

    it('several commands: a chooser lists each in mono; Down + Enter sends the picked one', () => {
      const { onChoose, onCancel } = setup({ blockedCommands: ['rm a', 'curl b', 'sqlite3 c'] })
      fireEvent.click(screen.getByRole('menuitem', { name: 'Allow blocked…' }))
      expect(onChoose).not.toHaveBeenCalled()
      const items = screen.getAllByRole('menuitem', { name: /^(rm a|curl b|sqlite3 c)$/ })
      expect(items.map((i) => i.textContent)).toEqual(['rm a', 'curl b', 'sqlite3 c'])
      expect(document.activeElement).toBe(items[0])
      key('ArrowDown')
      expect(document.activeElement).toBe(items[1])
      // a held key never picks
      fireEvent.keyDown(window, { key: 'Enter', repeat: true })
      expect(onChoose).not.toHaveBeenCalled()
      key('Enter')
      expect(onChoose).toHaveBeenCalledTimes(1)
      expect(onChoose).toHaveBeenCalledWith({ ...allow, allow_command: 'curl b' })
      expect(onCancel).not.toHaveBeenCalled()
    })

    it('several commands: clicking one sends it; the placeholder body is never sent', () => {
      const { onChoose } = setup({ blockedCommands: ['rm a', 'curl b'] })
      fireEvent.click(screen.getByRole('menuitem', { name: 'Allow blocked…' }))
      fireEvent.click(screen.getByText('curl b'))
      expect(onChoose).toHaveBeenCalledTimes(1)
      const body = onChoose.mock.calls[0]![0]
      expect(body.allow_command).toBe('curl b')
      expect(JSON.stringify(body)).not.toContain('retry')
    })

    it('Escape closes the chooser first, then the wheel', () => {
      const { onChoose, onCancel } = setup({ blockedCommands: ['rm a', 'curl b'] })
      fireEvent.click(screen.getByRole('menuitem', { name: 'Allow blocked…' }))
      key('Escape')
      expect(screen.queryByText('curl b')).toBeNull()
      expect(screen.getByRole('menuitem', { name: 'Allow blocked…' })).toBeTruthy()
      expect(onCancel).not.toHaveBeenCalled()
      key('Escape')
      expect(onCancel).toHaveBeenCalledTimes(1)
      expect(onChoose).not.toHaveBeenCalled()
    })

    it('closes the chooser, without error, if the command list empties while it is open', () => {
      const { onChoose, rerender } = setup({ blockedCommands: ['rm a', 'curl b'] })
      fireEvent.click(screen.getByRole('menuitem', { name: 'Allow blocked…' }))
      rerender(
        <Wheel
          center={C}
          nextMoves={moves}
          blockedCommands={[]}
          openedBy="keyboard"
          onChoose={onChoose}
          onCancel={vi.fn()}
          nodeLabel="How auth works"
        />,
      )
      key('ArrowDown')
      expect(screen.queryByText('rm a')).toBeNull()
      expect(onChoose).not.toHaveBeenCalled()
    })

    it('Enter that opens the chooser (keyboard) picks nothing', () => {
      const { onChoose } = setup({ blockedCommands: ['rm a', 'curl b'] })
      key('ArrowUp') // wraps from Deeper to the last wedge, Allow blocked…
      expect(document.activeElement?.getAttribute('aria-label')).toBe('Allow blocked…')
      key('Enter')
      expect(screen.getByText('rm a')).toBeTruthy()
      expect(onChoose).not.toHaveBeenCalled()
    })
  })
})
