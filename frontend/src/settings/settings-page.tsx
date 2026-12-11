import { useEffect, useState, type ReactElement } from 'react'
import { api } from '../api/client'
import { AvatarMenu, type Me } from '../app/avatar-menu'
import { AutoGlyph } from '../app/mode-switch'
import { RemoteBadge, TopBar } from '../app/top-bar'
import { DeleteAccount, LostSessions } from './danger-zone'
import { ConnectedAccounts, LinkFailure } from './identity'
import { useSettings, type CommandMode } from './use-settings'

const MODES: { id: CommandMode; name: string; when: string; desc: ReactElement | string }[] = [
  {
    id: 'read_only',
    name: 'Read-only',
    when: 'For sensitive repos',
    desc: 'No shell at all. The crew can only list folders, read files and search.',
  },
  {
    id: 'safe',
    name: 'Safe',
    when: 'For normal exploring',
    desc: (
      <>
        Commands on your allowlist run in the sandbox. Anything else is blocked and logged, and the
        step carries on without it. You can still run a blocked command once with{' '}
        <b>Allow blocked…</b> on that waypoint&apos;s wheel.
      </>
    ),
  },
  {
    id: 'auto',
    name: 'Auto',
    when: 'For running tests and builds',
    desc: (
      <>
        Every command runs in the sandbox without a gate. The mode switch turns red and every step
        records{' '}
        <span className="pill-auto">
          <AutoGlyph />
          Auto
        </span>
        . The sandbox has no network, so installs like <code>npm install</code> fail.
      </>
    ),
  },
]

const WHAT: Record<string, string> = {
  ls: 'list a folder',
  cat: 'print a file',
  head: 'first lines',
  tail: 'last lines',
  wc: 'count lines',
  find: 'find files',
  tree: 'folder outline',
  rg: 'search, fast',
  grep: 'search',
  'git status': 'working tree',
  'git log': 'history',
  'git diff': 'changes',
  'git show': 'one commit',
  'git blame': 'who changed a line',
}

const SECTIONS = [
  ['connected', 'Connected accounts'],
  ['model', 'Provider and model'],
  ['mode', 'Command mode'],
  ['allowlist', 'Safe-mode allowlist'],
  ['lost', 'Sessions I can no longer open'],
  ['account', 'Delete my account'],
] as const

function same(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((x, i) => x === b[i])
}

function clock(d: Date): string {
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
}

export function SettingsPage(): ReactElement {
  const [me, setMe] = useState<Me | null>(null)
  const { settings, error, savedAt, save } = useSettings()
  const [adding, setAdding] = useState('')
  const query = new URLSearchParams(window.location.search)
  const linkError = query.get('link_error')

  useEffect(() => {
    api
      .get('/api/me')
      .then(setMe)
      .catch(() => undefined) // 401 redirects inside the client
  }, [])

  const removed = settings
    ? settings.default_allowlist.filter((c) => !settings.allowlist.includes(c))
    : []
  const pick = removed.includes(adding) ? adding : (removed[0] ?? '')

  return (
    <div className="screen-page settings-screen">
      <TopBar crumb={<span className="crumb">Settings</span>}>
        <RemoteBadge />
        {settings ? <span className="model quiet">{settings.model}</span> : null}
        <span className="owner">{me && <AvatarMenu me={me} />}</span>
      </TopBar>
      <div className="settings">
        <nav className="snav" aria-label="Settings sections">
          <ul>
            {SECTIONS.map(([id, name]) => (
              <li key={id}>
                <a href={`#${id}`}>{name}</a>
              </li>
            ))}
          </ul>
        </nav>

        <main className="sheet">
          <h1>Settings</h1>
          <p className="saved">
            These apply to your own next steps only. Changes save as you make them
            {savedAt ? (
              <>
                ; last saved <span className="num">{clock(savedAt)}</span>
              </>
            ) : null}
            .
          </p>
          {linkError && <LinkFailure reason={linkError} />}
          {me && <ConnectedAccounts me={me} focusGithub={query.get('connect') === 'github'} />}
          {error ? (
            <p role="alert" className="err-text">
              Couldn&apos;t save that change. The saved settings are shown.
            </p>
          ) : null}
          {!settings ? (
            <p role="status" className="quiet">
              Loading…
            </p>
          ) : (
            <>
              <section className="sect" id="model" aria-labelledby="h-model">
                <h2 id="h-model">Provider and model</h2>
                <p className="lead">
                  Each step records the provider and model it used, so changing them never rewrites
                  a waypoint you already have.
                </p>
                <ul className="choices" role="radiogroup" aria-label="Provider">
                  <li>
                    <label className="choice">
                      <input type="radio" name="prov" checked readOnly />
                      <span className="name">Google Gemini</span>
                      <span className="aside">Remote</span>
                      <span className="desc">
                        Everything in a step&apos;s context, including code from the repo, is sent
                        to Google. The Remote badge in the top bar stays on.
                      </span>
                    </label>
                  </li>
                  <li>
                    <label className="choice" aria-disabled="true">
                      <input type="radio" name="prov" disabled />
                      <span className="name">Local model (Ollama)</span>
                      <span className="tag">Later</span>
                      <span className="desc">
                        Runs on your own machine, so code never leaves it. Not in this release.
                      </span>
                    </label>
                  </li>
                </ul>
                <div className="row2">
                  <div className="field">
                    <label htmlFor="model-sel">Model</label>
                    <select
                      className="select m"
                      id="model-sel"
                      value={settings.model}
                      onChange={(e) => save({ model: e.target.value })}
                    >
                      {(settings.allowed_models.includes(settings.model)
                        ? settings.allowed_models
                        : [settings.model, ...settings.allowed_models]
                      ).map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                    <p className="help">
                      From the models your aHoy operator allows. aHoy never asks you for an API key.
                    </p>
                  </div>
                </div>
              </section>

              <section className="sect" id="mode" aria-labelledby="h-mode">
                <h2 id="h-mode">Command mode</h2>
                <p className="lead">
                  How shell commands are handled in your next steps. Reading files and searching
                  work in every mode. Press <kbd>Shift+Tab</kbd> in a session to cycle it.
                </p>
                <ul className="choices" role="radiogroup" aria-label="Command mode">
                  {MODES.map((m) => (
                    <li key={m.id}>
                      <label className="choice">
                        <input
                          type="radio"
                          name="mode"
                          checked={settings.mode === m.id}
                          onChange={() => save({ mode: m.id })}
                        />
                        <span className={`name${m.id === 'auto' ? ' modename' : ''}`}>
                          {m.id === 'auto' ? <AutoGlyph /> : null}
                          {m.name}
                          {m.id === 'safe' ? <span className="tag">Default</span> : null}
                        </span>
                        <span className="when">{m.when}</span>
                        <span className="desc">{m.desc}</span>
                      </label>
                    </li>
                  ))}
                </ul>
              </section>

              <section className="sect" id="allowlist" aria-labelledby="h-allow">
                <h2 id="h-allow">Safe-mode allowlist</h2>
                <p className="lead">
                  Programs the crew may run in Safe mode. A git entry also names its subcommand.
                  Arguments are free, except the flags listed below. You can remove any of the
                  defaults and add them back; other programs can&apos;t be added.
                </p>
                <ul className="allow" aria-label="Allowed commands">
                  {settings.allowlist.map((c) => (
                    <li key={c}>
                      <code>{c}</code>
                      <span className="what">{WHAT[c] ?? ''}</span>
                      <button
                        type="button"
                        className="x"
                        aria-label={`Remove ${c}`}
                        onClick={() =>
                          save({ allowlist: settings.allowlist.filter((x) => x !== c) })
                        }
                      >
                        <svg className="ic" viewBox="0 0 16 16" aria-hidden="true">
                          <path d="M4.5 4.5l7 7M11.5 4.5l-7 7" />
                        </svg>
                      </button>
                    </li>
                  ))}
                </ul>
                <div className="addrow">
                  <label className="lab" htmlFor="add-cmd">
                    Add back
                  </label>
                  <select
                    className="select m"
                    id="add-cmd"
                    value={pick}
                    disabled={removed.length === 0}
                    onChange={(e) => setAdding(e.target.value)}
                  >
                    {removed.length === 0 ? <option value="">Nothing removed</option> : null}
                    {removed.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn quiet"
                    disabled={removed.length === 0}
                    onClick={() => {
                      // Keep the default order so the list reads the same after a re-add.
                      const next = settings.default_allowlist.filter(
                        (c) => settings.allowlist.includes(c) || c === pick,
                      )
                      save({ allowlist: next })
                      setAdding('')
                    }}
                  >
                    Add command
                  </button>
                  <span className="spacer" />
                  <button
                    type="button"
                    className="btn quiet"
                    disabled={same(settings.allowlist, settings.default_allowlist)}
                    title={
                      same(settings.allowlist, settings.default_allowlist)
                        ? 'The list already matches the default'
                        : undefined
                    }
                    onClick={() => save({ allowlist: [...settings.default_allowlist] })}
                  >
                    Reset to default
                  </button>
                </div>
                <details className="flags">
                  <summary>Always blocked in Safe mode, even for listed programs</summary>
                  <p>
                    Chaining, pipes and redirects: <code>;</code> <code>&amp;&amp;</code>{' '}
                    <code>||</code> <code>|</code> <code>&gt;</code> <code>&lt;</code>{' '}
                    <code>`</code> <code>$(</code> and newlines. Plus these flags, which can run
                    other programs or write files:
                  </p>
                  <table className="ftable">
                    <thead>
                      <tr>
                        <th scope="col">Program</th>
                        <th scope="col">Blocked</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr>
                        <td>
                          <code>find</code>
                        </td>
                        <td>
                          <code>-exec</code> <code>-execdir</code> <code>-ok</code>{' '}
                          <code>-okdir</code> <code>-delete</code> <code>-fprint</code>{' '}
                          <code>-fprint0</code> <code>-fprintf</code> <code>-fls</code>
                        </td>
                      </tr>
                      <tr>
                        <td>
                          <code>rg</code>
                        </td>
                        <td>
                          <code>--pre</code> <code>--pre-glob</code> <code>--search-zip</code>{' '}
                          <code>-z</code>
                        </td>
                      </tr>
                      <tr>
                        <td>
                          <code>tree</code>
                        </td>
                        <td>
                          <code>-o</code>
                        </td>
                      </tr>
                      <tr>
                        <td>
                          <code>git</code>
                        </td>
                        <td>
                          options before the subcommand (<code>-c</code> <code>-C</code>{' '}
                          <code>--git-dir</code> …), <code>--ext-diff</code> <code>--textconv</code>{' '}
                          <code>--output</code>
                        </td>
                      </tr>
                      <tr>
                        <td>
                          <code>git show</code>
                        </td>
                        <td>
                          a <code>rev:path</code> whose path is on the denylist
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </details>
              </section>
              <LostSessions />
              {me ? <DeleteAccount me={me} /> : null}
            </>
          )}
        </main>

        <aside className="margin" aria-label="In every mode">
          <h3>In every mode</h3>
          <ul>
            <li>A step never stops to ask you. It ends as one waypoint or one error.</li>
            <li>
              Commands run in a throw-away sandbox: no network, an empty environment, and the repo
              mounted read-only.
            </li>
            <li>
              <code>.env*</code> <code>*.pem</code> <code>*.key</code> <code>id_*</code> are deleted
              from every snapshot and refused by name.
            </li>
            <li>
              Git history is not filtered. A secret committed in the past is still in it; Auto mode
              can reach it.
            </li>
          </ul>
        </aside>
      </div>
    </div>
  )
}
