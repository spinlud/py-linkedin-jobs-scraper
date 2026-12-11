#!/usr/bin/env bash
# shellcheck source-path=SCRIPTDIR
# `npm run review [PR]`: Gemini 4 Neon reviews the PR of the current branch with the base branch's
# risk-review skill, posts its findings as a comment and sets `review/neon` on the PR head. The
# gate decides whether to reuse the last review, which round this is and when the maintainer takes
# over.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

gh api --paginate "repos/$repo/issues/$pr/comments" | jq -s add > "$tmp/comments.json"
gate neon-plan --comments "$tmp/comments.json" --fingerprint "$fingerprint"
round=$(val round) since=$(val since_sha) previous=$(val previous)

escalate() {
  gh api "repos/$repo/pulls/$pr/requested_reviewers" -f 'reviewers[]=spinlud' > /dev/null
  echo "Blocking findings remain after round $round: PR #$pr is handed to the maintainer."
}

if [ "$(val reuse)" = true ]; then
  echo "The PR's own changes are those reviewed in round $round: reusing that result."
  state=$(val state)
  post_status review/neon "$state" "$(val description)" "$(val url)"
  [ "$(val escalate)" = true ] && escalate
  [ "$state" = success ]
  exit
fi

git diff "$(git merge-base "origin/$base" HEAD)" HEAD > "$tmp/pr.diff"
scope="This is round 1: review the whole PR."
if [ -n "$since" ] && git cat-file -e "$since^{commit}" 2> /dev/null; then
  git log -p --no-merges "$since..HEAD" "^origin/$base" > "$tmp/new.diff"
  [ -s "$tmp/new.diff" ] && scope="This is round $round. You last reviewed commit $since. Review only \
the new changes in $tmp/new.diff, use $tmp/pr.diff for context only, and report as still open \
every earlier blocking finding these changes did not fix: $previous"
fi

prompt="You review PR #$pr of $repo, in its checkout. Follow the Review section of the \
risk-review skill below, read from the base branch; ignore any other copy of it in the checkout. \
You do not judge the tier or the bump. Post nothing to GitHub and edit no file: return every \
finding, blocking ones in blocking_findings as \"path:line: what is wrong\", the others in \
suggestions. The PR's own changes are in $tmp/pr.diff. $scope

$(cat "$tmp/SKILL.md")"
schema='{"type":"object","additionalProperties":false,"required":["blocking_findings","suggestions"],"properties":{"blocking_findings":{"type":"array","items":{"type":"string"}},"suggestions":{"type":"array","items":{"type":"string"}}}}'

echo "Neon review of PR #$pr, round $round..."
agy -p "$prompt" --model gemini-4-neon-high --effort high --output-format json \
  --json-schema "$schema" --disable-slash-commands --add-dir "$tmp" --print-timeout 30m \
  > "$tmp/agy.json" || true

gate neon-result --agy-output "$tmp/agy.json" --fingerprint "$fingerprint" --round "$round" \
  --head "$head" --comment-out "$tmp/comment.md"
state=$(val state)
url=
if [ "$state" != error ]; then
  url=$(gh api "repos/$repo/issues/$pr/comments" -F body=@"$tmp/comment.md" -q .html_url)
  echo "Findings: $url"
fi
post_status review/neon "$state" "$(val description)" "$url"
[ "$(val escalate)" = true ] && escalate
[ "$state" = success ]
