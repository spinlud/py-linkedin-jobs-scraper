---
status: accepted
---

# Agents merge and release; the maintainer reviews only high blast radius

Agents merge their own PRs, and every merge whose version is above every `v*` tag is published to PyPI and tagged. The maintainer's approval is needed only when a PR is judged high risk or touches a code-owned file. GitHub enforces this through `CODEOWNERS`, the "master" ruleset and its required checks (`ci`, `review`, `review/neon`, `e2e/live`), not through agent instructions. The design is on [#207](https://github.com/spinlud/py-linkedin-jobs-scraper/issues/207).

**Why.** Most PRs are well scoped and tested, so the maintainer's merge, release and deployment clicks added only delay, and master drifted ahead of PyPI between releases.

## Non-obvious choices

- **No file-length cap.** It pushes agents to split modules into shallow pieces; structural drift is caught by the design questions both reviewers ask on every PR.
- **No merge queue.** It needs an organization-owned repo and conflicts with statuses posted locally; "branches must be up to date" takes its place.
- **`pyproject.toml` and `uv.lock` are not code-owned.** Every releasing PR bumps them, and owning them would send every release to the maintainer; dependency changes are high risk by the rubric instead.
- **The risk tier is judged in CI, not by the authoring agent.** The author's own environment would be judging its own work.
- **The rubric and the gate script are read from `master`.** A PR cannot weaken the rules that judge it.
- **Neon reviews locally, Opus in CI.** Neon runs on the maintainer's AI Pro subscription, which has no CI key; Opus on paid API credits is kept for the judge and for high-risk reviews.
- **Locally posted statuses guard against mistakes, not malice.** `review/neon` and `e2e/live` can be posted by any account with Write access; the hard guarantees are `CODEOWNERS`, the rulesets and the CI checks.
- **GitHub's stale-approval dismissal is off.** The gate counts an approval while the PR's own changes keep the fingerprint it was given on, so updating the branch from master does not force a re-approval.
- **The release workflow tags after publishing.** A `v*` tag always names a version on PyPI, and tags can be neither deleted nor moved.

## Supersedes

The November standing preferences: no metered API key in CI; LLM reviewers advise, never block; live suites only at checkpoints; merging and releasing only when the user asks.
