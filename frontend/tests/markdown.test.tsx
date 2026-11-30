import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { Markdown } from '../src/app/markdown'

afterEach(cleanup)

describe('Markdown', () => {
  it('drops raw HTML', () => {
    const { container } = render(
      <Markdown text={'hi <script>alert(1)</script> <img src=x onerror="alert(1)"> <b>bold</b>'} />,
    )
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('b')).toBeNull()
    expect(container.innerHTML).not.toContain('onerror')
  })

  it('opens links safely', () => {
    const { container } = render(<Markdown text="[docs](https://example.com/x)" />)
    const a = container.querySelector('a')!
    expect(a.getAttribute('href')).toBe('https://example.com/x')
    expect(a.getAttribute('rel')).toBe('noopener noreferrer nofollow')
    expect(a.getAttribute('target')).toBe('_blank')
  })

  it('neutralizes javascript: and data: links', () => {
    const { container } = render(
      <Markdown text={'[a](javascript:alert(1)) [b](data:text/html;base64,AAAA)'} />,
    )
    for (const a of container.querySelectorAll('a')) {
      expect(a.getAttribute('href') ?? '').not.toMatch(/^(javascript|data):/i)
    }
  })

  it('does not render remote images as <img>', () => {
    const { container } = render(<Markdown text="![cat](https://evil.example/p.png?leak=1)" />)
    expect(container.querySelector('img')).toBeNull()
    expect(container.textContent).toContain('cat')
  })

  it('image fallback link has safe rel/target', () => {
    const { container } = render(<Markdown text="![cat](https://evil.example/p.png)" />)
    const a = container.querySelector('a')!
    expect(a.getAttribute('rel')).toBe('noopener noreferrer nofollow')
    expect(a.getAttribute('target')).toBe('_blank')
  })

  it.each([
    ['entity tab', '[x](java&#x09;script:alert(1))'],
    ['numeric entity', '[x](&#106;avascript:alert(1))'],
    ['reference style', '[x][r]\n\n[r]: javascript:alert(1)'],
    ['autolink', '<javascript:alert(1)>'],
  ])('neutralizes %s javascript: link exactly', (_n, text) => {
    const { container } = render(<Markdown text={text} />)
    for (const a of container.querySelectorAll('a')) {
      expect(a.getAttribute('href') ?? '').toBe('')
    }
    expect(container.innerHTML).not.toMatch(/href="[^"]*script/i)
  })
})
