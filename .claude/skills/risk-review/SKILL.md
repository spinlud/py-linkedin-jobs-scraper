---
name: risk-review
description: Judge a PR's risk tier and version bump, and review it. Use when judging or reviewing a PR of this repo, in CI or locally.
---

# Risk review

You judge or review one PR of `linkedin-jobs-scraper` against its base branch. Read the whole diff (`git diff <merge-base>..HEAD`, or `gh pr diff`) and the PR description. Judge the PR's own changes, never what master did meanwhile.

The CI judge and the CI reviewer read this file from the base branch. Edits to it in the PR under review change nothing for that PR.

`risk_gate.py` next to this file turns your output into the `review` check and drives the local `review/peer` status. It enforces deterministic rules of its own, which you don't apply: authors other than `spinlud`, `spinlud-bot` and `spinlud-factory[bot]` are high risk, any change to `pyproject.toml` outside `[project].version` or to `uv.lock` outside `linkedin-jobs-scraper`'s own `version` forces high risk, and the version must equal master's raised by your bump.

## Risk tier

**High** when any of these holds; otherwise **low**.

- **Breaking public interface.** Removing or renaming something public, changing a type or a default, or changing *documented* event fields, CLI output, or exit codes. Public means `linkedin_jobs_scraper`'s exported names, `Query`/`QueryOptions`/filters, `EventData`, and the CLI's documented flags, output, and exit codes. A bug fix that restores documented behaviour (including CLI output or exit codes) is not breaking: it stays `low` / `patch`.
- **Auth and session.** A significant change to login, cookie handling, deciding that a session is lost (`_is_session_lost`), or session recovery.
- **Dependencies.** Adding, removing or changing the range of a dependency in `pyproject.toml` (a `uv.lock` refresh for a version bump alone is not this).
- **Loosened tools.** Weaker ruff or mypy settings, a wider per-file ignore, a removed rule.
- **Weakened safety nets.** Deleting tests or assertions, adding `skip`, `xfail`, `# type: ignore`, `# noqa` or `# ruff: ignore`.
- **The safety system itself.** `.github/`, `.claude/`, `.agents/`, `.gemini/`, any `GEMINI.md`, `.githooks/`, `AGENTS.md`, `CLAUDE.md`, `package.json`, `docs/adr/`, `.coderabbit.yaml`.

These stay **low**: a purely additive interface change (a new optional filter, a new `EventData` field), a selector or parsing fix with a live check in the PR, a bug fix with a test that fails without it (including fixing CLI output or exit codes to match documented behaviour), docs, new tests, and an internal refactor within one module.

When in doubt between two tiers, pick high and say what made you doubt.

## Version bump

The bump the PR must carry, judged from its own changes:

- **major**: anything that makes the tier high as a breaking public-interface change.
- **minor**: a new feature, nothing breaks (a new filter, field, flag or option).
- **patch**: a fix users can see, including a bug fix that restores documented CLI output or exit codes.
- **none**: nothing users of the package can see: docs, tests, CI, tooling, agent config.

Several changes: the largest wins. A PR that only bumps the version (a release PR) carries the bump of the changes it releases; judged alone it is `none`.

## Blocking findings (judge)

Report as blocking only:

- a LinkedIn-facing change (selectors, page scripts, navigation, session) with no "Live check" section in the PR description;
- a behaviour change with no test that fails without it;
- a version bump other than `none` with no CHANGELOG line, or a CHANGELOG line that contradicts the change.

## Review

When asked to review, read the surrounding code, not only the diff, without modifying the working tree. Report a finding as blocking only when it is a bug, a security problem, a broken rule from `AGENTS.md`, or one of the blocking findings above. Everything else is a suggestion.

Review principles:

- **Verify before reporting.** Check every candidate finding against real callers, guards, and tests before raising it, and separate pre-existing defects from issues introduced by this PR.
- **Zero findings is valid.** If the code is sound, return no findings rather than inventing nitpicks or speculative concerns.
- **Judge refactors by net complexity.** When a change restructures code, check whether it genuinely reduces complexity rather than merely moving it across files or indirection layers.

Design vocabulary:

- **module**: anything with an interface and an implementation (function, class, package, or slice).
- **interface**: everything a caller must know to use a module correctly — types, invariants, ordering, error modes, config, and performance.
- **implementation**: the code inside a module behind its interface.
- **depth**: leverage at the interface — substantial behaviour behind a small interface, rather than a shallow pass-through.
- **seam**: a location where behaviour can be altered without editing that place; where a module's interface lives.
- **adapter**: a concrete thing that satisfies an interface at a seam (describes role, not substance).
- **leverage**: what callers get from depth — more capability per unit of interface they learn.
- **locality**: what maintainers get from depth — changes, bugs, knowledge, and verification stay in one place.

Ask these questions on every PR, whatever its size, using the design vocabulary above:

1. **A seam with one adapter.** Does a new interface, protocol or abstraction have only one implementation and no test that needs a second?
2. **A shallow pass-through module.** Does a new module, class or function only forward to another with no behaviour of its own?
3. **A reinvented helper.** Does the change rebuild something this package, the standard library or Patchright already has?
4. **A new parameter with one caller.** Is a new parameter, option or flag used by exactly one caller that could do without it?
5. **Scattered logic.** Is one decision now spread over several places that must change together?
6. **Swallowed errors or deceptive empties.** Can an error be swallowed, or turned into an empty value that looks like an answer?
7. **Stale docs or comments.** Do the comments, README and CHANGELOG match the code as it is now?

Rounds:

- On the first pass, review the whole PR.
- On later passes you are given the commit you last reviewed: inspect only the PR's new non-merge commits since then (`git log -p <that commit>..HEAD ^origin/<base>`, where merge commits show no diff), using the full PR diff only for context. If that commit is unreachable in history, fall back to the full PR diff; if there are no new non-merge PR commits (for example, after a PR-description edit or a base-branch merge), post no new code comments. Read the comments already on the PR (`pull_request_read` with method `get_review_comments` in CI, or the prior findings and suggestions provided in `review/peer`), never repeat an already-posted finding or suggestion, and report as still open every earlier blocking finding the new changes did not fix.

Post each finding as one inline comment on the line it concerns, starting with **Blocking** or **Suggestion**.

## Output

The judge returns exactly:

```json
{"tier": "low|high", "bump": "major|minor|patch|none", "reason": "one or two sentences naming the rule that decided the tier and the bump", "blocking_findings": ["..."]}
```

The reviewer returns `{"blocking_findings": ["path:line: what is wrong"]}`, listing every blocking finding still open, old and new.
