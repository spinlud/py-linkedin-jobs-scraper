#!/usr/bin/env bash
# shellcheck source-path=SCRIPTDIR
# `npm run test:e2e:live [PR]`: runs the live suite on the PR head with the signed-in test profile
# and sets `e2e/live` on it when every test passed. An earlier pass on the same fingerprint is
# reused without a live run, and a PR that touches only allowlisted non-runtime, non-live-e2e paths
# passes without one. With `LI_E2E_LOCK_FILE` set, live runs that share the profile queue on that
# file with flock(1).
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
if [ -n "${LI_E2E_LOCK_FILE:-}" ]; then
  # Sandboxes that share one profile run the live suite under this lock, one at a time. The lock
  # ends with e2e.sh: Chrome does not inherit it, and `lijs` CLI runs on the profile never take it.
  command -v flock > /dev/null || die 'LI_E2E_LOCK_FILE needs flock(1)'
  exec 9>> "$LI_E2E_LOCK_FILE"
  flock -n 9 || { echo "Waiting for the live run holding $LI_E2E_LOCK_FILE..."; flock 9; }
  # SingletonLock points at <hostname>-<pid> of the Chrome that holds the profile. In this
  # sandbox, a dead pid means a killed Chrome. From another sandbox, a closing Chrome removes it
  # within seconds, so one still there after a minute was left by a killed Chrome, or belongs to a
  # `lijs` run in that sandbox, which this cannot tell apart.
  if [ -L "$lock" ]; then
    owner=$(readlink "$lock")
    if [ "${owner%-*}" = "$HOSTNAME" ]; then
      kill -0 "${owner##*-}" 2> /dev/null && die "Chrome ${owner##*-} is using $LI_CHROME_USER_DATA_DIR"
    else
      echo "Waiting for the Chrome of $owner to release $LI_CHROME_USER_DATA_DIR..."
      for _ in $(seq 60); do
        [ -L "$lock" ] || break
        sleep 1
      done
    fi
    rm -f "$LI_CHROME_USER_DATA_DIR"/Singleton{Lock,Cookie,Socket}
  fi
fi
{ [ -L "$lock" ] || [ -e "$lock" ]; } && die "another Chrome is using $LI_CHROME_USER_DATA_DIR"

npm run test:e2e -- --junitxml="$tmp/e2e.xml" || true
gate e2e-result --junit "$tmp/e2e.xml" --fingerprint "$fingerprint"
[ "$(val passed)" = true ] || die 'the live suite did not pass: e2e/live not posted'
post_status e2e/live success "$(val description)"
