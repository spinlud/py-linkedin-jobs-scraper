#!/usr/bin/env bash
# shellcheck source-path=SCRIPTDIR
# `npm run test:e2e:live [PR]`: runs the live suite on the PR head with the signed-in test profile
# and sets `e2e/live` on it when every test passed. An earlier pass on the same fingerprint is
# reused without a live run, and a PR that touches only allowlisted non-runtime, non-live-e2e paths
# passes without one.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

[ -z "$(git status --porcelain)" ] || die 'the working tree has changes: the tested commit must be the PR head'

git -c core.quotepath=false diff --name-only --no-renames "$(git merge-base "origin/$base" HEAD)" HEAD > "$tmp/changed-files.txt"
gate e2e-required --changed-files "$tmp/changed-files.txt"
if [ "$(val required)" = false ]; then
  post_status e2e/live success 'no runtime or live-e2e changes, live suite not required'
  exit
fi

for sha in $(gh api --paginate "repos/$repo/pulls/$pr/commits" -q '.[].sha'); do
  gh api --paginate "repos/$repo/commits/$sha/statuses"
done | jq -s add > "$tmp/statuses.json"
gate e2e-reuse --statuses "$tmp/statuses.json" --fingerprint "$fingerprint"
if [ -n "$(val description)" ]; then
  echo "An earlier live run passed on the same changes: reusing it."
  post_status e2e/live success "$(val description)"
  exit
fi

export LI_CHROME_USER_DATA_DIR=${LI_CHROME_USER_DATA_DIR:-$HOME/.lijs/chrome-profile}
lock="$LI_CHROME_USER_DATA_DIR/SingletonLock"
{ [ -L "$lock" ] || [ -e "$lock" ]; } && die "another Chrome is using $LI_CHROME_USER_DATA_DIR"

npm run test:e2e -- --junitxml="$tmp/e2e.xml" || true
gate e2e-result --junit "$tmp/e2e.xml" --fingerprint "$fingerprint"
[ "$(val passed)" = true ] || die 'the live suite did not pass: e2e/live not posted'
post_status e2e/live success "$(val description)"
