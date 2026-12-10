# Spec slice: Sandbox — command modes, shell gate, runner

Part of [SPEC.md](../SPEC.md) (v6.1). Read the core first; this slice holds the command modes, the Safe-mode gate, escalation and the per-step sandbox container.
Decisions: D11, D16 · Plan: [tasks/sandbox.md](../tasks/sandbox.md) · Often read with: [harness.md](harness.md) (tool loop)

## User stories

- **US7 Command modes:** A mode switch in the top bar (shortcut: Shift+Tab, only while focus is on the page body or the chart, so it never takes over backward focus movement inside a control) sets how commands are handled for my next steps. The mode used is recorded on each step.
- **US8 Blocked commands:**
  - When a mode refuses a command, the model is told it was blocked and the step continues. The waypoint panel's route list shows each blocked call in slate with a slash.
  - The waypoint's "N blocked" label counts these calls. The canvas draws no separate mark for a blocked call. The waypoint's wheel offers "Allow blocked…". Choosing it starts a child step that runs that exact command once.

## Command modes (per user, separate from the wheel)

| Mode | Shell behaviour | When to use |
|---|---|---|
| **Read-only** | No shell at all. Only `list_dir`, `read_file` and `search` | Sensitive repo, or you only want reading |
| **Safe** (default) | Allowlisted commands run in the sandbox. Everything else is **blocked and logged**, and the step continues | Normal exploring |
| **Auto** | Every command runs in the sandbox, without a gate. The mode badge shows red | When you want the model to run tests and builds |

The modes apply to repo sessions. **Document sessions have no shell**, so the mode does not apply to them: the mode switch is shown disabled with the tooltip "No commands in document sessions", and their steps record `mode = "read_only"`.

In **every** mode:
- A step never pauses (D9).
- The denylist (`.env*`, `*.pem`, `*.key`, `id_*`) is applied in two ways. Matching files are **deleted from the snapshot's working tree** when it is fetched, so no tool or command can read them from disk. And the tools and the gate refuse paths that match it **by name**.
- **The denylist does not filter git history.** A secret committed in the past is still in the fetched history (up to `GIT_HISTORY_DEPTH` commits). Safe mode blocks the obvious routes to it (below), but the denylist is a guard, not a confidentiality boundary for history. Auto mode can reach history freely.
- Commands run only inside the step's sandbox container (D16): no network, empty environment, repo root as working directory, timeout.
- The repo mount is read-only. In Auto mode, the repo is copied into a throw-away tmpfs at `/work` when the container starts, commands run there, and it is discarded when the step ends.

Because the sandbox has no network, Auto mode cannot install dependencies (`npm install`, `pip install`). Commands that need them fail and the model sees the error.

An "Ask each command" mode that pauses mid-step is deliberately left out, because it breaks D9. An **Accept-edits**-style mode arrives together with a file-edit tool, after the MVP.

## Architecture notes

- **The sandbox runner is a separate Python process** (`ahoy-runner`, same package, driving the `docker` CLI through `asyncio.create_subprocess_exec`, so no Docker SDK dependency) and the only component with access to the container runtime. The backend never mounts the Docker socket. The runner exposes four calls over a Unix socket: `start_step(step_id, snapshot_id, mode)`, `run(step_id, argv | shell_cmd, timeout_s)`, `end_step(step_id)` and `extract(session_id, original_path)` (see "Sources").
- Bind-mount sources are resolved by the Docker daemon on the host, so `REPO_CACHE_DIR` must be **the same absolute path** on the host and inside any container that writes or reads it (e.g. `/var/lib/ahoy/repo-cache` mounted at the same path). In dev the backend and runner run directly on the host.

## Sandbox (D16)

Only the `shell` tool uses the step sandbox (document extraction uses the same runner with its own image; see "Architecture"). `list_dir`, `read_file` and `search` run in the backend against the read-only snapshot, with path resolution that resolves symlinks and rejects anything outside the snapshot root.

Per step, the runner starts one container at the step's first shell call, reuses it for that step's later calls, and destroys it when the step ends:
- Runtime: Docker Engine with **gVisor (`runsc`)** in production and CI. On macOS dev, `AHOY_SANDBOX_RUNTIME=runc` (Docker's default) with the same flags; the runner refuses `runc` when `AHOY_ENV=prod`.
- Image: a pinned minimal image with `git`, `ripgrep`, coreutils, `python3` and `node` (for Auto-mode test runs). Its system gitconfig sets `safe.directory=*`, because the snapshot is owned by a different uid than the sandbox user.
- `--network none`, `--user 65534:65534`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--read-only` root filesystem, `--pids-limit 128`, `--memory 1g`, `--cpus 1`.
- The snapshot is bind-mounted **read-only** at `/repo`. Read-only and Safe modes use `/repo` as the working directory.
- **Auto mode:** a tmpfs is mounted at `/work` with `--tmpfs /work:rw,exec,size=512m,uid=65534,gid=65534`. When the container starts, the runner copies `/repo` into it and runs `chmod -R u+w /work`, because the snapshot's read-only mode bits survive the copy. Commands run in `/work` and can create files and run scripts there. It behaves the same on `runc` and `runsc` and is thrown away with the container. `/tmp` is a 64 MB `noexec` tmpfs in every mode.
- Environment: only `PATH`, `HOME=/tmp`, `LANG=C.UTF-8`. No secrets of any kind exist inside the container.
- Each command: 30 s timeout. Whole step: the container is killed after 10 minutes regardless.
- The runner enforces the denylist a second time for any path argument it can see, so a gate bug alone does not expose a denylisted name.

## Shell gate (from Tools)

**Safe-mode allowlist** (default; per user, a user may remove entries and re-add any default, but never add another program, since `sh`, `node` or `python` would defeat Safe mode): `ls`, `cat`, `head`, `tail`, `wc`, `find`, `rg`, `grep`, `tree`, `git status`, `git log`, `git diff`, `git show`, `git blame`.

In Safe mode, allowed commands are parsed with `shlex.split` and executed by the runner as an argv list, which means **no shell is involved**, so chaining is impossible. Any of `;` `&&` `||` `|` `>` `<` `` ` `` `$(` or a newline blocks the command before parsing anyway. Auto mode runs through `/bin/sh -c` inside the sandbox.

**Safe-mode flag denylist.** Several allowlisted programs can run other programs or write files through flags. In Safe mode the gate blocks:

| Command | Blocked flags and forms |
|---|---|
| `find` | `-exec`, `-execdir`, `-ok`, `-okdir`, `-delete`, `-fprint`, `-fprint0`, `-fprintf`, `-fls` |
| `rg` | `--pre`, `--pre-glob`, `--search-zip` / `-z` |
| `tree` | `-o` |
| `git` (any) | global options before the subcommand (`-c`, `-C`, `--exec-path`, `--git-dir`, `--work-tree`), `--ext-diff`, `--textconv`, `--output`, `--upload-pack`, `--open-files-in-pager` |
| `git show` | a `<rev>:<path>` argument whose path matches the denylist |
| `git log`, `git diff`, `git show` | run with exclude pathspecs appended (`-- ':(exclude,glob)**/.env*' ':(exclude,glob)**/*.pem' ':(exclude,glob)**/*.key' ':(exclude,glob)**/id_*'`), unless the command already has a pathspec, in which case a denylisted pathspec is blocked |

The table is data in `gate.py` and covered by the gate test suite.

**Escalation (US8):** "Allow blocked…" starts a child step pre-authorized to run **exactly that command string, once**. The server accepts it only when the string equals a blocked command of the parent waypoint's own step (else 422 `bad_allow_command`) and writes the step's instruction itself. The resulting tool node is recorded with `approved_by=<owner user id>`; the steps row holds `allow_command` and `steered_by`. The wedge is shown to the owner only, in Safe mode. Like every command, it runs in the sandbox.

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `GET` / `PUT` | `/api/me/settings` | Mode, allowlist, model id (from an operator-allowed list; never a key) |

## UI

- **Settings page:** command mode, Safe-mode allowlist, model, "Sessions I can no longer open" (delete only), and "Delete my account".

## Tests

- **Backend unit tests (pytest):**
  - The gate, for every mode:
    - chaining, pipes, redirects, `$(...)`, newlines, denylisted paths
    - every row of the Safe-mode flag denylist, `git show <rev>:.env`, exclude pathspecs appended
    - pre-authorization matches only the exact string
  - Path resolution: `../` escapes, absolute paths, symlinks pointing out of the snapshot
- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - A step with blocked commands still ends in a waypoint
  - "Allow blocked…" runs the command exactly once, recorded with the owner's id
  - The mode is recorded on the step
- **Sandbox tests (need Docker + gVisor; run in CI and before release):**
  - No network (`curl`, DNS lookup fail)
  - Environment holds only `PATH`, `HOME`, `LANG`; no host process environment is visible through `/proc`
  - `git log` works on the snapshot (`safe.directory`)
  - Cannot write to `/repo` in any mode; Auto-mode writes in `/work` vanish after the step
  - Cannot see another snapshot or the cache root
  - Denylisted files are absent from the working tree
  - Fork bomb and memory hog are killed by limits; the step still ends in a node
