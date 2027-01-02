# AGENTS.md

`linkedin-jobs-scraper` is a PyPI library and CLI that scrapes LinkedIn jobs through an authenticated headless Chrome. The entry points are the scripts in `package.json`. A sibling npm package aims for feature parity.

## Agent skills

### Issue tracker

Issues and specs are tracked in GitHub Issues (`spinlud/py-linkedin-jobs-scraper`) via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` + `docs/adr/` at the repo root). See `docs/agents/domain.md`.

## Build contract

- Work on one branch per spec or feature and open a PR; land tickets as commits on that branch with no per-ticket version bump.
- Never commit local planning files (specs, tickets, or scratch notes).
- `npm run check` must pass before pushing (`npm run fix` applies safe fixes; `npm run hooks`, once per clone, runs the check on every commit).
- Every behaviour change comes with a test that fails without it.
- A PR that users can see carries one release: the version bump in `pyproject.toml` (`uv version --bump major|minor|patch`, which also updates `uv.lock`) and its CHANGELOG line. Merging it publishes to PyPI. The bump follows `.claude/skills/risk-review/SKILL.md`; docs, tests, CI and agent config carry none.
- Design with the vocabulary defined in `.claude/skills/risk-review/SKILL.md` (`module`, `interface`, `implementation`, `depth`, `seam`, `adapter`, `leverage`, `locality`). If a change needs a new module, seam or public parameter that its spec or issue does not name, stop and say so instead of adding it.
- A suppressed rule carries its reason: `# ruff: ignore[CODE] reason` on its own line above the statement for ruff, `# type: ignore[code]  # reason` at the end of the line for mypy.
- Comments are in English and describe the code as it is now. Why it changed goes in the commit message.
- A new filter also goes in the CLI and the README; a new `EventData` field in the README and `tests/shared.py`.

## Only when the user asks

- Push or delete a `v*` tag, yank a release, or approve a PR.
- Edit the rulesets, the `pypi` environment or the repo settings.

## Designing for users

Every change serves both CLI users (interactive terminal and shell pipes) and Python API users.

- **One vocabulary everywhere.** Keep one name per concept across Python APIs, `Event*` fields, CLI flags/choices, and the README. Derive kebab-case CLI tokens from enum names, and reuse existing field names and enums before introducing a synonym or near-duplicate.
- **Easy defaults, low ceremony.** Running a command or method with only its primary argument should produce immediately useful output with safe pacing and automatic session discovery—no extra flags required to make common runs readable or safe.
- **Composable by construction.** Keep stdout strictly for data and stderr for progress, warnings, and errors. When designing a new command or field, ensure any URL or identifier one command emits is accepted directly as input by the command that consumes it (e.g., `job_id`, `link`, and `job_links` → `lijs job` / `scrape_job`).
- **Clean output in every format.** Design TTY `table` output for effortless scanning (vertical layout when records are wide or text-heavy, clickable URLs, control characters stripped, no dead columns for unrequested opt-in fields). Keep `json`/`jsonl` natively typed and `csv` cleanly parseable—never leaking raw Python reprs—and distinguish unknown (`None`) from observed empty (`0`, `[]`, `{}`).
- **Fail fast with actionable feedback.** Validate inputs before launching Chrome, tell the user what to use instead when an argument is wrong or unsupported, and surface distinct failure modes via documented exit codes and events rather than silent empty success.
- **Honest labels and privacy notes.** Name defaults and limits faithfully (e.g., LinkedIn's `Top` vs chronological sort, approximate dates, rounded counts, preview lists), and document any personal-data fields alongside how to omit them with `--fields`.

## Working with LinkedIn

Most of these fail silently or cost the account, and offline tests stay green.

- **Look like a person's browser.** Each Chrome flag, CDP call and request is something LinkedIn can detect. Use the page as a person would, and never call LinkedIn's internal endpoints. Keep the default `slow_mo=0.8`, and one query at a time.
- **Absence proves nothing.** A navigation returns as soon as its response starts (`wait_until='commit'`) and the cookies read are those of the url on screen, so a missing element or cookie often means "not yet" or "throttled". Wait for a positive sign, and judge a lost session only with `_is_session_lost`.
- **A job is its id, never its position.** The list streams in and re-renders.
- **Anchor on meaning.** Class names are generated: use `componentkey`, `data-testid`, `aria-label`, `href` paths and text shapes. Page scripts return raw strings; Python parses them, tested with strings captured live.
- **Capture, don't guess.** Selectors, filter codes and URL parameters come from a real page, and a new filter is proven by comparing live results with and without it.

## Live runs

Live runs use the signed-in test profile (`LI_CHROME_USER_DATA_DIR=~/.lijs/chrome-profile`), one at a time: persistent profile launches fail fast when `SingletonLock` is present. A failure usually means LinkedIn changed its page.

- **Live checks.** Run a scoped one whenever a change needs it, during development too: one query and a handful of jobs through the CLI. A PR that touches LinkedIn-facing code (selectors, page scripts, navigation, session) has a "Live check" section with the command and what it showed.
- **Before every PR merges,** `npm run test:e2e:live` sets `e2e/live` on the PR head: it runs the full live suite whenever any changed path touches runtime code, packaging/scripts, or the live e2e suite, and posts a pass without a live run only when every changed path falls in the non-runtime allowlist.

## Ship contract

`master` requires `ci`, `review`, `review/peer` and `e2e/live`, an up-to-date branch, and the maintainer's approval for code-owned files (`.github/CODEOWNERS`) or high-risk PRs. The `review` check runs in CI with `.claude/skills/risk-review/SKILL.md` and `risk_gate.py` read from `master` (Claude Opus at high effort); a maintainer approval matching the PR's fingerprint overrides model findings and posts a green `review/peer` status.

1. Open the PR ready for review, then run `npm run review`: peer review (Gemini 4 Neon at high thinking, through `agy -p`) reviews it and sets `review/peer`.
2. Fix each blocking finding, from peer review or from the `review` check (follow it with `gh pr checks --watch`: its record comment is edited in place, not re-posted), or say in the PR why it does not apply, then run `npm run review` again. After 5 rounds the PR hands off to the maintainer.
3. Run `npm run test:e2e:live` on every PR.
4. Enable auto-merge (`gh pr merge --auto --merge`). Keep the branch up to date when `master` moves; the gate reuses reviews, live passes and approval while the PR's fingerprint is unchanged (including across version renumbering).

A fork PR: the maintainer reads it before you run its code live, post its statuses, or enable auto-merge.

A bad release is undone by a revert PR that ships as the next patch. The PR that fixes an escaped bug adds a test that fails without the fix, and a rubric line in `.claude/skills/risk-review/SKILL.md` when the original PR should have gone to the maintainer.
