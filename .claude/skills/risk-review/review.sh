#!/usr/bin/env bash
# shellcheck source-path=SCRIPTDIR
# `npm run review [PR]`: peer review (Gemini 4 Neon at high thinking via `agy -p`, on the Google
# subscription `agy` is signed in to) reviews the PR of the current branch with the base branch's
# risk-review skill, posts its findings as a comment and sets `review/peer` on the PR head. The
# gate decides whether to reuse the last review, which round this is and when the maintainer
# takes over.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

model=gemini-4-neon-high
provider=agy

gh api --paginate "repos/$repo/issues/$pr/comments" | jq -s add > "$tmp/comments.json"
gate peer-plan --comments "$tmp/comments.json" --fingerprint "$fingerprint"
round=$(val round)
since=$(val since_sha)
previous=$(val previous)
previous_suggestions=$(val previous_suggestions)

escalate() {
  gh api "repos/$repo/pulls/$pr/requested_reviewers" -f 'reviewers[]=spinlud' > /dev/null
  echo "Blocking findings remain after round $round: PR #$pr is handed to the maintainer."
}

if [ "$(val reuse)" = true ]; then
  echo "The PR's own changes are those reviewed in round $round: reusing that result."
  state=$(val state)
  post_status review/peer "$state" "$(val description)" "$(val url)"
  [ "$(val escalate)" = true ] && escalate
  [ "$state" = success ]
  exit
fi

git diff "$(git merge-base "origin/$base" HEAD)" HEAD > "$tmp/pr.diff"
if [ "$round" -gt 1 ]; then
  scope="This is round $round: review the whole PR, report as still open every earlier blocking \
finding these changes did not fix: $previous, and do not repeat earlier suggestions that were \
already seen or addressed: $previous_suggestions"
else
  scope="This is round 1: review the whole PR."
fi
if [ -n "$since" ] && git cat-file -e "$since^{commit}" 2> /dev/null; then
  git log -p --no-merges "$since..HEAD" "^origin/$base" > "$tmp/new.diff"
  [ -s "$tmp/new.diff" ] && scope="This is round $round. You last reviewed commit $since. Review only \
the new changes in $tmp/new.diff, use $tmp/pr.diff for context only, report as still open \
every earlier blocking finding these changes did not fix: $previous, and do not repeat \
earlier suggestions that were already seen or addressed: $previous_suggestions"
fi

prompt="You review PR #$pr of $repo, in its checkout. Follow the Review section of the \
risk-review skill below, read from the base branch; ignore any other copy of it in the checkout. \
You do not judge the tier or the bump. Post nothing to GitHub and edit no file: return every \
finding, blocking ones in blocking_findings as \"path:line: what is wrong\", the others in \
suggestions. You have no shell: every command is refused. Read files only in the checkout and \
in $tmp: reading any other path ends the review with no result. The PR's own changes are in \
$tmp/pr.diff. $scope

$(cat "$tmp/SKILL.md")"
schema='{"type":"object","additionalProperties":false,"required":["blocking_findings","suggestions"],"properties":{"blocking_findings":{"type":"array","items":{"type":"string"}},"suggestions":{"type":"array","items":{"type":"string"}}}}'

# The reviewer reads the checkout and `$tmp`, and nothing else: no command, no file write, no
# network, no file outside those two directories. An empty `agentMode` is the mode that asks
# before a tool call no rule covers, and print mode ends the run when it would ask.
settings=$(jq -cn --arg tmp "$tmp" --arg signin "$HOME/.gemini" '{
  agentMode: "",
  allowNonWorkspaceAccess: false,
  permissions: {
    allow: ["read_file(\($tmp))"],
    deny: [
      "command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)",
      "read_file(\($signin))"
    ]
  }
}')
echo "Peer review ($model) of PR #$pr, round $round..."
agy -p "$prompt" --model "$model" --effort high --output-format json --json-schema "$schema" \
  --disable-slash-commands --print-timeout 30m --settings "$settings" > "$tmp/peer.json" || true

gate peer-result --peer-output "$tmp/peer.json" --fingerprint "$fingerprint" --round "$round" \
  --head "$head" --comment-out "$tmp/comment.md" --model "$model" --provider "$provider"
state=$(val state)
url=
if [ "$state" != error ]; then
  url=$(gh api "repos/$repo/issues/$pr/comments" -F body=@"$tmp/comment.md" -q .html_url)
  echo "Findings: $url"
fi
post_status review/peer "$state" "$(val description)" "$url"
[ "$(val escalate)" = true ] && escalate
[ "$state" = success ]
