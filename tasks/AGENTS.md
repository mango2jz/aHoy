# tasks

**Parent context:** `../AGENTS.md`
**Generated:** 2026-11-24 · **Updated:** 2026-12-02

## Purpose

The implementation plan and task checklist for the aHoy MVP. They are derived from `../SPEC.md` v6.1 (hosted, GitHub sign-in, authz, sandbox; v6 adds documents and the known-knowns intake), revised after an architect review and two critic passes; Phase 8 holds the v6 tasks; the v6.1 Explore… wedge is folded into T10, T11, T41, T50, T51, T52 and T57. Until 2026-12-02 the tasks were one `todo.md`; they are now split into one plan file per capability, named like the spec slices in `../spec/`. Downstream commands such as `/build` read `plan.md` for the order and the capability file for the task.

## Key Files

| File | Description |
|------|-------------|
| `plan.md` | The plan itself: the installed toolchain, the architecture decisions (including the flat-vs-union Turn schema fallback), the dependency graph, the task conventions (sizes, definition of done), an index of the 8 phases with each task's capability file, checkpoints A–H with their checkboxes, what can run in parallel, the v6 impact on the existing build, the risks, and 5 open questions (the v6 ones are in SPEC.md) |
| `platform.md`, `auth.md`, `github.md`, `sandbox.md`, `harness.md`, `steering.md`, `sources.md`, `claims.md` | The 58 tasks (T1–T58), one file per capability, each in build order and grouped by phase. Each task lists its acceptance criteria, how to verify it, the files it touches, its dependencies and its size. Each file names its phase brief: the core spec plus the slices to read |
| `build-status.md` | What was actually built per phase, and how it differs from the spec and the plan files |

## For AI Agents

### Working In This Directory
- **Never overwrite or delete unchecked tasks.** They may be in progress in another session. To change the plan, edit it in place and note why.
- **Tick `- [ ]` → `- [x]` only after the task's Verify command passes.**
- **Checkpoints are human gates** and live in `plan.md`. Stop at each one and report.
- **A task lives in exactly one capability file.** Moving it to another file keeps its ID; update the index line in `plan.md`.
- **Record the outcome of the T2 spike and the T39 probe in `plan.md`** → Architecture Decisions. Did Gemini accept the union schema, or did we fall back to the flat one?
- **Open questions in `plan.md`:** who writes the Python, the fixture repo, the dev GitHub App, the VM provider, Auto mode. Q2 must be answered **before T31**; Q1 and Q3 at Checkpoint A.
- **Every new route that takes a session/step id must be added to the authz sweep table** (`BT/test_authz_sweep.py`), or that test fails.
- **Keep task IDs stable** (T1…T58). Commits and later notes refer to them.
- **UI tasks obey `../DESIGN.md` and the `../design/sketch/` examples.** A task that touches `F` (components, screens, styles, wheel, chart) lists the matching sketch (`main.html`, `start.html`, `blocked.html`, `error.html`, `settings.html`) in its "files it touches" or Verify line, and its acceptance criteria include "matches the sketch and breaks no Do/Don't in `DESIGN.md`". When you write or revise such a task, add that line; when you build one, read both first. The full rules are in `../AGENTS.md` → UI Rules.
- **A screen with no sketch** is derived from `DESIGN.md`; note that in the task and in `build-status.md`. **A deviation from the sketch or `DESIGN.md`** is recorded in `build-status.md` with the reason, like any other deviation.

### Common Patterns
- Paths in the plan files use shorthand: `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`.
- Sizes follow S (1–2 files) / M (3–5 files), counting hand-written files; tool-generated files and one-line wiring edits are named but not counted. Split a task that grows past 5.
- `FE` = `frontend/e2e`.

## Dependencies

### Internal
- `../SPEC.md`, (core) and `../spec/<capability>.md` (slices), which every task traces back to (user stories, success criteria 1–21)
- `../DESIGN.md` (the UI design system) and `../design/sketch/` (the HTML screens that show it), which every UI task must follow

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
