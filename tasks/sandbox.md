# Plan: Sandbox

Tasks for path resolution and read-only tools, the gate, the sandbox runner, the shell tool, settings and modes, Allow blocked…. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/sandbox.md](../spec/sandbox.md), [spec/harness.md](../spec/harness.md) (tools, loop).

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 1: Foundation

- [x] **T3: Path resolution + read-only tools**
  - **Acceptance:**
    - `sandbox.paths.resolve(snapshot_root, path)` rejects `../` escapes, absolute paths, symlinks whose target is outside the snapshot, and denylisted names (`.env*`, `*.pem`, `*.key`, `id_*`).
    - `list_dir` (depth ≤3, `.gitignore` via `pathspec`), `read_file` (≤500 lines from `start_line`), `search` (≤50 hits; rg when present, else Python; both skip denylisted files and never follow symlinks out).
    - Tools take a `Snapshot` (read-only root) argument, never a global repo path. The repo map notes empty submodule directories and LFS pointer files.
  - **Verify:** `uv run pytest BT/test_paths.py BT/test_tools_fs.py` (table-driven escape suite on a `tmp_path` repo with planted symlinks)
  - **Files:** `B/sandbox/paths.py`, `B/tools/fs.py`, `B/tools/search.py`, `BT/test_paths.py`, `BT/test_tools_fs.py`
  - **Deps:** T1 · **Size:** M

- [x] **T12: Gate**
  - **Acceptance:**
    - `gate.check(cmd, mode, policy, pre_authorized) -> Decision(run|block, reason, argv | shell_cmd)`.
    - Read-only blocks every command. Safe runs only single, simple, allowlisted commands and returns an argv. Auto returns a `shell_cmd` for everything except commands that name a denylisted path.
    - Chaining tokens (`;` `&&` `||` `|` `>` `<` `` ` `` `$(` and newline) are blocked in Safe mode.
    - Every row of SPEC's **Safe-mode flag denylist** is enforced; `git show <rev>:<denylisted>` is blocked; exclude pathspecs are appended to `git log/diff/show` without a pathspec.
    - Pre-authorization matches the exact string only.
  - **Verify:** `uv run pytest BT/test_gate.py --cov=ahoy.harness.gate --cov-branch --cov-fail-under=100` (table-driven, ≥60 cases incl. every command in success criterion 4)
  - **Files:** `B/harness/gate.py`, `BT/test_gate.py`
  - **Deps:** T1 (any time) · **Size:** S

## Phase 5: Sandbox, shell and command modes

- [ ] **T24: Sandbox runner + image + sandbox tests** *(built and reviewed 2026-12-02; local runc suite green; ticked once the runsc CI job is green)*
  - **Acceptance:**
    - `ahoy-runner`: Unix-socket server with `start_step(step_id, snapshot_id, mode)`, `run(step_id, argv | shell_cmd, timeout_s)`, `end_step(step_id)`; drives the `docker` CLI via `create_subprocess_exec`.
    - Container flags exactly as SPEC → Sandbox. Auto mode: `--tmpfs /work:rw,exec,size=512m,uid=65534,gid=65534`, `/repo` copied in at start, then `chmod -R u+w /work`; commands run there. Step container killed after 10 min.
    - Runtime from `AHOY_SANDBOX_RUNTIME` (`runsc` | `runc`); refuses `runc` when `AHOY_ENV=prod`. Re-checks the denylist on visible path arguments.
    - `runner/Dockerfile`: pinned base, git, ripgrep, coreutils, python3, node; system gitconfig `safe.directory=*`.
    - CI gains a `sandbox` job on Ubuntu that installs `runsc`, registers it with Docker and runs `-m sandbox` with `AHOY_SANDBOX_RUNTIME=runsc`.
    - E2E: T38's `globalSetup` also starts `ahoy-runner` and waits until its Unix socket accepts a connection (it has no HTTP port); the CI E2E job builds the sandbox image and uses `runc`.
  - **Verify:** `uv run pytest BT/test_sandbox.py -m sandbox` locally (runc): no network (curl + DNS), env is only PATH/HOME/LANG, no host env via `/proc`, `git log` works, `/repo` not writable in any mode, Auto mode can create a file inside a copied subdirectory and run a copied `./script.sh`, Auto writes in `/work` vanish, other snapshots invisible, fork bomb and memory hog killed. Same suite green on `runsc` in CI.
  - **Files:** `B/runner/server.py`, `B/runner/docker.py`, `B/sandbox/runner_client.py`, `runner/Dockerfile`, `BT/test_sandbox.py` (wiring: `ahoy-runner` script entry in `pyproject.toml`, CI job, `FE/global-setup.ts`)
  - **Deps:** T1, T32, T38 · **Size:** M

- [x] **T13: Shell tool via runner + block-and-continue** *(v4: local subprocess + env scrub)*
  - **Acceptance:**
    - `shell` passes the gate decision to the runner: argv for Safe and pre-authorized commands, `/bin/sh -c` for Auto. 30 s timeout; output to the model capped at 300 lines / 24 KB; full output (≤1 MB) in the node.
    - A blocked command inserts a `blocked` node, the model gets "blocked by captain's policy; continue without it", and the step still ends in a waypoint. Mode, provider, model and `steered_by` are on the `steps` row.
    - Runner failure, or a command killed by limits, → the step still ends in a node, never hangs. `end_step` is always called.
  - **Verify:** `uv run pytest BT/test_shell.py BT/test_loop.py` (+ `-m sandbox` case for the limits kill)
  - **Files:** `B/tools/shell.py`, `B/harness/loop.py`, `BT/test_shell.py`
  - **Deps:** T6, T12, T24 · **Size:** M

- [x] **T14: Settings API + settings page + mode UI**
  - **Acceptance:**
    - `B/api/me.py` takes over `/api/me`, the notice ack route, and adds `GET`/`PUT /api/me/settings`: mode, allowlist, model id from `ALLOWED_MODELS`; never a key. Default Safe. Only the caller's future steps are affected.
    - Settings page: mode, allowlist editor, model picker.
    - Top bar: `owner/repo @ sha`, mode switch (Shift+Tab), red Auto badge, always-on "Remote: Gemini" badge. Blocked calls appear as slate slash rows in the waypoint panel's route list. The chart shows "N blocked" under the waypoint label.
  - **Verify:** `uv run pytest BT/test_api_settings.py`, `npm test`, `FE/modes.spec.ts`
  - **Files:** `B/api/me.py`, `F/settings/settings-page.tsx`, `F/app/top-bar.tsx`, `BT/test_api_settings.py`, `FE/modes.spec.ts`
  - **Deps:** T11, T13 · **Size:** M

- [x] **T15: "Allow blocked…" escalation**
  - **Acceptance:**
    - The wedge appears only on waypoints whose step had blocked commands, only for the owner; picking a command sends `allow_command`.
    - The child step runs exactly that string once in the sandbox, with `approved_by=<owner id>`. A second identical call in the same step is blocked.
  - **Verify:** `uv run pytest BT/test_escalation.py` and `FE/blocked.spec.ts`
  - **Files:** `B/api/steer.py`, `B/harness/loop.py`, `F/wheel/wedges.ts`, `BT/test_escalation.py`, `FE/blocked.spec.ts`
  - **Deps:** T14 · **Size:** M
