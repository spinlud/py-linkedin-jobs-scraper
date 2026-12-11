# AGENTS.md

`linkedin-jobs-scraper` is a PyPI library and CLI that scrapes LinkedIn jobs through an authenticated headless Chrome. The entry points are the scripts in `package.json`. A sibling npm package aims for feature parity.

## Every change

- Work on a branch and open a PR. `npm run check` must pass first; `npm run fix` applies the safe fixes. `npm run hooks`, once per clone, makes every commit run the check.
- A behaviour change comes with a test that fails without it.
- A PR that users can see carries its release: the version bump in `pyproject.toml` (`uv version --bump major|minor|patch`, which also updates `uv.lock`) and its CHANGELOG line. Merging it publishes to PyPI. The bump follows the risk-review skill; docs, tests, CI and agent config carry none.
- Design with the `codebase-design` vocabulary. If a change needs a new module, seam or public parameter that its spec or issue does not name, stop and say so instead of adding it.
- A suppressed rule carries its reason: `# ruff: ignore[CODE] reason` on its own line above the statement for ruff, `# type: ignore[code]  # reason` at the end of the line for mypy.
- Comments are in English and describe the code as it is now. Why it changed goes in the commit message.
- A new filter also goes in the CLI and the README; a new `EventData` field in the README and `tests/shared.py`.

## Only when the user asks

- Push or delete a `v*` tag, yank a release, or approve a PR.
- Edit the rulesets, the `pypi` environment or the repo settings.

## Working with LinkedIn

Most of these fail silently or cost the account, and offline tests stay green.

- **Look like a person's browser.** Each Chrome flag, CDP call and request is something LinkedIn can detect. Use the page as a person would, and never call LinkedIn's internal endpoints. Keep the default `slow_mo=0.8`, and one query at a time.
- **Absence proves nothing.** A navigation returns as soon as its response starts (`wait_until='commit'`) and the cookies read are those of the url on screen, so a missing element or cookie often means "not yet" or "throttled". Wait for a positive sign, and judge a lost session only with `_is_session_lost`.
- **A job is its id, never its position.** The list streams in and re-renders.
- **Anchor on meaning.** Class names are generated: use `componentkey`, `data-testid`, `aria-label`, `href` paths and text shapes. Page scripts return raw strings; Python parses them, tested with strings captured live.
- **Capture, don't guess.** Selectors, filter codes and URL parameters come from a real page, and a new filter is proven by comparing live results with and without it.

## Live runs

Live runs use the signed-in test profile (`LI_CHROME_USER_DATA_DIR=~/.lijs/chrome-profile`), one at a time: Chrome locks a profile. A failure usually means LinkedIn changed its page.

- **Live checks.** Run a scoped one whenever a change needs it, during development too: one query and a handful of jobs through the CLI. A PR that touches LinkedIn-facing code (selectors, page scripts, navigation, session) has a "Live check" section with the command and what it showed.
- **Before every PR merges,** `npm run test:e2e:live` sets `e2e/live` on the PR head: it runs the full suite when the PR's version changed, and posts a pass without a live run otherwise.

## Review and merge

`master` requires `ci`, `review`, `review/neon` and `e2e/live`, an up-to-date branch, and the maintainer's approval for code-owned files (`.github/CODEOWNERS`). The `review` check judges the risk tier and the bump in CI with the risk-review skill read from `master`; a high-risk PR also gets an Opus review and waits for the maintainer.

1. Open the PR ready for review, then run `npm run review`: Gemini 4 Neon reviews it and sets `review/neon`.
2. Fix each blocking finding, from Neon or from the `review` check, or say in the PR why it does not apply, then run `npm run review` again. After 5 rounds the PR goes to the maintainer.
3. Run `npm run test:e2e:live` on every PR.
4. Enable auto-merge (`gh pr merge --auto --merge`). Bring the branch up to date when master moves; the gate reuses the reviews, the live run and the approval while the PR's own changes are the same.

A fork PR: the maintainer reads it before you run its code live, post its statuses, or enable auto-merge.

A bad release is undone by a revert PR that ships as the next patch. The PR that fixes an escaped bug adds a test that fails without the fix, and a rubric line in the risk-review skill when the original PR should have gone to the maintainer.
