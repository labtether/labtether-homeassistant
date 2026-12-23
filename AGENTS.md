# AGENTS.md — LabTether Home Assistant

Home Assistant custom integration and add-on.

## Read first

Claude Code (Opus 5.6), Gemini and Codex all load this file. Do
not add a `CLAUDE.md`.

This file covers routine work in this repo. The workspace guide,
`../AGENTS.md` (from a worktree:
`$HOME/Development/LabTether/AGENTS.md`), has the full rules, lab
machines and release stages. Read it before release, signing, QA, lab or
cross-repo work. If the two disagree, the workspace guide wins; fix the stale
line here.

## How to work

- Carry the task to a checked result. Make routine, reversible choices
  yourself. Stop to ask only for a decision that is the owner's or a boundary
  below, and keep doing independent work while you wait.
- Check the branch and dirty files before editing; leave unrelated work alone.
  Reuse this checkout. Worktrees go under
  `$HOME/.codex/worktrees/LabTether/`; throwaway files go in the
  task's `work/` folder or `mktemp -d`, never directly in `$HOME` or
  `$HOME/Development`. Clean up only what you created.
- Run one broad build or suite at a time and reuse existing caches.
- Reply in short, plain words: what changed, whether it worked, what is next.
- User-facing text follows "No AI slop" below.

## No AI slop (owner rule)

Applies to every word a person reads: UI, CLI output, log and error messages,
docs, README, release notes, store listings, mockups and demo data. These are
the workspace "No AI Slop" rules in `../AGENTS.md`; keep the two in sync.

- Keep normal homelab words: device, node, host, hub, agent, VM, LXC,
  container, stack, pool, dataset, snapshot, backup, restore, SSH, console,
  VNC, RDP, uptime, latency, logs, alerts, webhooks, cron. Keep page names.
- State facts LabTether knows. No guesses ("probably", "likely", "should be")
  and no advice paragraphs. Put the fix in a button or a command.
- Do not explain or restate the screen: no subtitle that repeats the list's
  counts, no "Here you can…", no "You get an email for each".
- Labels are a verb or a noun ("Start VM", "Snooze"), not a sentence. Status
  is a word plus a time: "Offline since 21:12", "Recovered at 14:05".
- Cut hype: seamless, effortless, powerful, robust, blazing fast, magic,
  supercharge, unleash, elevate, next-level, game-changer, best-in-class,
  single pane of glass, mission control, peace of mind, "at a glance".
- Cut filler: simply, just, "That's it.", "No more X", "Say goodbye to X",
  "everything you need", "takes care of the rest".
- Cut structure tells: "X, Y, Z — tagline", "Not just X. It's Y.", questions
  as headings, em dashes used as commas, stacked adjectives, lists of three
  by habit.
- Cut internal words from user text: canonical, operator, lane, bucket,
  projection, entitlements, reconciliation, mutation, orchestration,
  provenance, dogfood, "source of truth", handoff, surfaces, preflight. Show
  no job or request IDs, raw event codes, bare status codes or API routes.
- No made-up numbers, fake testimonials or lorem ipsum. Demo data uses
  made-up host names, never the owner's real machines.
- Visuals: no icon in a coloured box as decoration, no rainbow charts, no
  decorative blobs, gradient washes or emoji icons. Text meets WCAG AA 4.5:1.

Read user-facing text once against this list before you ship it.

## Notes

- `docs/development.md` says how to test and release. `addon/labtether/DOCS.md`
  is for people who run the add-on. Change the page in the same commit as the
  code.
- Open work is in `TODO.md` in the workspace folder above this repo, not here.
- What changed, why and what was checked goes into the commit message, not into
  a report in this repo.

## Boundaries

- Run VMs, Docker stacks, simulator QA, installed-agent tests and long suites
  on the lab test machines named in the workspace guide, never on the
  development laptop. One test file, lint or one compile is fine locally.
- Machines the workspace guide marks as no-touch are out of scope: do not
  query, operate on or cite them.
- Signing material stays in its local-only folder outside every repository.
  Never list, copy, print, stage or upload any of it. Signing and notarization
  need the owner's go-ahead for each release.
- Removing repos, branches, worktrees, user files or dirty work needs an exact
  preview and the owner's approval.
- Prefer a scoped disposable token or an existing session to changing auth.
  Before any temporary auth change, set restore traps and confirm the original
  state afterwards. Never rotate the owner password when a safer route exists.
- In `zsh`, `status` is reserved; name exit codes `rc` or `exit_code`.
- Keep personal details out of files, test data and commit messages: real
  names, home folders, lab host names, home IP addresses, personal emails and
  tailnet names. Use neutral examples such as `/Users/demo`, `nas01` and
  `user@example.com`. `python3 scripts/ci/check-private-info.py` and CI block
  them; the workspace git hooks also block the exact private values.

## Checks

- Hard limit: 500 code lines per handwritten file (source, tests, scripts,
  executable CI/build/config), counted by pinned `cloc 2.10`. Run
  `python3 scripts/ci/check-line-limit.py` here. Split by responsibility; do
  not minify, number chunks or move code into data.
- Add or keep a test only when it catches a real fault or guards a user
  promise, and name that risk. Skip getter-only, duplicate and
  implementation-mirror tests. Docs-only edits need path, link, diff and
  line-limit checks, not builds.
- Before starting or rerunning remote CI, check the remaining minutes and
  spend cap and name what the run proves. Do not rerun for another green.
- Report what actually passed. A build does not prove runtime behavior, a mock
  does not prove a live result, and a backup is not a restore.
- CI runs on pull requests only. It does not run again on `main` after a
  merge, so do not wait for one. Before a release, run `ci.yml` by hand on
  `main`; that run does every check.
- These checks fail most often in CI. Run the ones your change touches before
  you push:
  - `python3 scripts/ci/check-private-info.py` for any change.
  - `./tests/addon_container_security_test.sh` for add-on Dockerfile, build
    input or image pin changes. It is this repo's most common CI failure and
    needs Docker, so run it on the Linux lab machine.
  - The affected `pytest` file for integration changes.
- Read a red run with `gh run view <run-id> --log-failed` and fix every failure
  in one push. A new push cancels the run in progress.
- Put related small fixes in one pull request. `main` requires an up-to-date
  branch, so each merge sends every other open pull request through CI again.

## This repo

- Integration: `custom_components/labtether/`. Add-on: `addon/labtether/`.
  Tests: `tests/`.
- Keep config-flow validation, coordinator lifecycle, entity identity and
  availability, and Hub REST, auth and polling behavior intact. Never block
  Home Assistant's event loop.
- Set up dev dependencies in the existing Python environment with
  `python -m pip install --require-hashes -r requirements-dev.txt`. Run one
  file, for example `python -m pytest tests/test_config_flow.py -v`.
- Unit tests use fixtures. Real Supervisor checks run only on the approved
  lab Home Assistant named in the workspace guide, which is in daily use: touch
  only the LabTether add-on, integration and their test entities, and remove
  test leftovers. No other Home Assistant is a test target.
- Keep integration and add-on versions and packaging in step. The add-on
  releases in the workspace companions stage, after the same-version Hub
  image is public.
