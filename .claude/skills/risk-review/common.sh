# shellcheck shell=bash
# Shared by review.sh and e2e.sh: the PR of the current branch, the gate read from its base
# branch, and the commit status posted on the PR head.
set -euo pipefail

repo=spinlud/py-linkedin-jobs-scraper

die() {
  echo "$*" >&2
  exit 1
}

if [ -n "${1:-}" ]; then
  pr=$1
else
  branch=$(git branch --show-current)
  [ -n "$branch" ] || die 'detached HEAD: pass the PR number'
  pr=$(gh pr list --repo "$repo" --head "$branch" --json number -q '.[0].number')
  [ -n "$pr" ] || die 'no PR for this branch'
fi
read -r base head < <(gh pr view "$pr" --repo "$repo" --json baseRefName,headRefOid -q '"\(.baseRefName) \(.headRefOid)"')
git fetch --quiet origin "$base"
[ "$(git rev-parse HEAD)" = "$head" ] || die "HEAD is not the head of PR #$pr ($head): push or pull first"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# The base branch's copy, so a PR cannot change how it is judged.
for file in risk_gate.py SKILL.md; do
  git show "origin/$base:.claude/skills/risk-review/$file" > "$tmp/$file"
done

# Runs a gate command; `val KEY` reads one of its outputs.
gate() {
  : > "$tmp/out"
  GITHUB_OUTPUT="$tmp/out" python3 "$tmp/risk_gate.py" "$@"
}
val() { sed -n "s/^$1=//p" "$tmp/out"; }

# post_status CONTEXT STATE DESCRIPTION [TARGET_URL]
post_status() {
  gh api "repos/$repo/statuses/$head" -f state="$2" -f context="$1" -f description="$3" \
    ${4:+-f target_url="$4"} > /dev/null
  echo "$1: $2 on $head ($3)"
}

gate fingerprint --base "origin/$base"
fingerprint=$(val fingerprint)
[ -n "$fingerprint" ] || die 'could not compute the fingerprint'
