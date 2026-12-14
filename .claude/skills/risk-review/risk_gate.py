"""Risk gate: turns facts about a PR into the verdict of the `review` check and of the statuses
posted locally, `review/peer` (`review.sh`) and `e2e/live` (`e2e.sh`).

The decision functions are pure: they take `gh api` JSON, the models' structured output, versions,
test reports and fingerprints, and return decisions. The I/O sits at the bottom of the file:
`fingerprint` runs git, and `main` is the command the `review` workflow and the local scripts call.

Usage (each JSON argument is a file holding `gh api` output):
  risk_gate.py plan --pull P --comments C [--fingerprint FP]
      [--base-pyproject BP] [--pr-pyproject HP] [--base-lock BL] [--pr-lock HL]
  risk_gate.py decide --pull P --comments C --master-pyproject M --pr-pyproject H --record-out O
      [--fingerprint FP] [--approval-fingerprint AFP]
      [--base-pyproject BP] [--base-lock BL] [--pr-lock HL]
      [--judge-ran] [--reviewer-ran] [--model M] [--provider P] [--timestamp TS]
      (judge and reviewer output in $JUDGE and $REVIEWER)
  risk_gate.py approval-commit --reviews R
  risk_gate.py fingerprint --base REF [--head REF]
  risk_gate.py peer-plan --comments C [--fingerprint FP]
  risk_gate.py peer-result --peer-output A --fingerprint FP --round N --head SHA --comment-out O
      [--model M] [--provider P] [--timestamp TS]
  risk_gate.py e2e-reuse --statuses S [--fingerprint FP]
  risk_gate.py e2e-required --changed-files F
  risk_gate.py e2e-result --junit J --fingerprint FP
  risk_gate.py release-tag --pyproject P   (tags read from `git tag --list 'v*'`)
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

MAINTAINER = 'spinlud'
BOT = 'spinlud-bot'
# The GitHub App the self-hosted factory opens PRs with.
FACTORY_APP = 'spinlud-factory[bot]'
PACKAGE_NAME = 'linkedin-jobs-scraper'
TRUSTED_AUTHORS = frozenset({MAINTAINER, BOT, FACTORY_APP})
# Author of the record comment: the workflow posts it with GITHUB_TOKEN.
RECORD_AUTHOR = 'github-actions[bot]'
RECORD_MARKER = '<!-- risk-review '
DEFAULT_CI_MODEL = 'gemini-4-neon'
DEFAULT_CI_PROVIDER = 'google-ai-studio'
DEFAULT_PEER_MODEL = 'opus'
DEFAULT_PEER_PROVIDER = 'anthropic'

Tier = Literal['low', 'high']
Bump = Literal['major', 'minor', 'patch', 'none']
TIERS: tuple[Tier, ...] = ('low', 'high')
BUMPS: tuple[Bump, ...] = ('major', 'minor', 'patch', 'none')


# Narrowing of untyped JSON


def _get(obj: object, *keys: str) -> object:
    for key in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _str(obj: object, *keys: str) -> str | None:
    value = _get(obj, *keys)
    return value if isinstance(value, str) else None


def _int(obj: object, *keys: str) -> int:
    value = _get(obj, *keys)
    return value if isinstance(value, int) else 0


def _list(obj: object) -> list[object]:
    if not isinstance(obj, list):
        raise ValueError(f'expected a JSON list, got {type(obj).__name__}')
    items: list[object] = list(obj)
    return items


# PR facts


@dataclass(frozen=True)
class Pull:
    number: int
    author: str
    head_sha: str
    is_fork: bool

    @property
    def trusted(self) -> bool:
        return self.author in TRUSTED_AUTHORS and not self.is_fork


def parse_pull(obj: object) -> Pull:
    """Reads `GET pulls/{n}`. A deleted fork (`head.repo` null) counts as a fork."""
    head_repo = _str(obj, 'head', 'repo', 'full_name')
    return Pull(
        number=_int(obj, 'number'),
        author=_str(obj, 'user', 'login') or '',
        head_sha=_str(obj, 'head', 'sha') or '',
        is_fork=head_repo is None or head_repo != _str(obj, 'base', 'repo', 'full_name'),
    )


_PROJECT_TABLE = re.compile(r'^\s*\[project\]\s*(?:#.*)?$')
_PACKAGE_TABLE = re.compile(r'^\s*\[\[package\]\]\s*(?:#.*)?$')
_ANY_TABLE = re.compile(r'^\s*\[')
_EXACT_VERSION_LINE = re.compile(r'^version\s*=\s*"[^"]*"$')
_VERSION_SENTINEL = 'version = "<VERSION>"'
_CHANGELOG_SENTINEL = '## [<VERSION>]'


def _split_eol(line: str) -> tuple[str, str]:
    content = line.rstrip('\r\n')
    return content, line[len(content) :]


def _toggle_multiline(content: str, quote: str | None) -> str | None:
    """Tracks TOML triple-quoted multiline strings across lines."""
    i = 0
    while i < len(content):
        if quote is None:
            if content[i] == '#':
                break
            for delim in ('"""', "'''"):
                if content.startswith(delim, i):
                    quote = delim
                    i += 3
                    break
            else:
                i += 1
        elif content.startswith(quote, i):
            quote = None
            i += 3
        else:
            i += 2 if quote == '"""' and content[i] == '\\' else 1
    return quote


def normalize_pyproject(text: str) -> str:
    """Replaces only the first `[project].version` assignment with a fixed sentinel."""
    out: list[str] = []
    in_project = False
    replaced = False
    multiline: str | None = None
    for line in text.splitlines(keepends=True):
        content, eol = _split_eol(line)
        if multiline is None:
            if _PROJECT_TABLE.match(content):
                in_project = True
            elif _ANY_TABLE.match(content):
                in_project = False
            elif in_project and not replaced and _EXACT_VERSION_LINE.match(content):
                out.append(f'{_VERSION_SENTINEL}{eol}')
                replaced = True
                continue
        out.append(line)
        multiline = _toggle_multiline(content, multiline)
    return ''.join(out)


def _normalize_lock_block(block: list[str]) -> tuple[list[str], bool]:
    if not block or not _PACKAGE_TABLE.match(_split_eol(block[0])[0]):
        return block, False
    name_line = f'name = "{PACKAGE_NAME}"'
    if not any(_split_eol(line)[0] == name_line for line in block[1:]):
        return block, False
    out = [block[0]]
    replaced = False
    for line in block[1:]:
        content, eol = _split_eol(line)
        if not replaced and _EXACT_VERSION_LINE.match(content):
            out.append(f'{_VERSION_SENTINEL}{eol}')
            replaced = True
        else:
            out.append(line)
    return out, replaced


def normalize_uv_lock(text: str) -> str:
    """Replaces only this package's own `version` line inside its `[[package]]` stanza."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines(keepends=True):
        if _ANY_TABLE.match(_split_eol(line)[0]) and current:
            blocks.append(current)
            current = []
        current.append(line)
    if current:
        blocks.append(current)

    out: list[str] = []
    replaced = False
    for block in blocks:
        normalized = block
        if not replaced:
            normalized, replaced = _normalize_lock_block(block)
        out.extend(normalized)
    return ''.join(out)


@dataclass(frozen=True)
class ManifestFiles:
    """Base and PR copies of `pyproject.toml` and `uv.lock` compared against the merge-base."""

    base_pyproject: str | None = None
    pr_pyproject: str | None = None
    base_lock: str | None = None
    pr_lock: str | None = None


def manifest_change_reasons(manifests: ManifestFiles) -> list[str]:
    """Deterministic high-risk triggers for non-version edits to pyproject.toml or uv.lock."""
    reasons: list[str] = []
    if (manifests.base_pyproject is not None or manifests.pr_pyproject is not None) and (
        manifests.base_pyproject is None
        or manifests.pr_pyproject is None
        or normalize_pyproject(manifests.base_pyproject)
        != normalize_pyproject(manifests.pr_pyproject)
    ):
        reasons.append('pyproject.toml changed outside [project].version')
    if (manifests.base_lock is not None or manifests.pr_lock is not None) and (
        manifests.base_lock is None
        or manifests.pr_lock is None
        or normalize_uv_lock(manifests.base_lock) != normalize_uv_lock(manifests.pr_lock)
    ):
        reasons.append(f'uv.lock changed outside {PACKAGE_NAME} version')
    return reasons


def forced_high_reasons(pull: Pull, manifests: ManifestFiles | None = None) -> list[str]:
    """The high-risk triggers decided without a model."""
    reasons: list[str] = []
    if not pull.trusted:
        who = 'a fork' if pull.is_fork else f'@{pull.author}'
        reasons.append(f'author is {who}, not the bot or the maintainer')
    if manifests is not None:
        reasons.extend(manifest_change_reasons(manifests))
    return reasons


# Versions


_VERSION = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)
_SEMVER = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')


def read_version(pyproject: str) -> str | None:
    """The `[project]` version of a pyproject.toml text."""
    section = re.search(r'^\[project\]$(.*?)(?=^\[|\Z)', pyproject, re.MULTILINE | re.DOTALL)
    match = _VERSION.search(section.group(1)) if section else None
    return match.group(1) if match else None


def bumped(version: str, bump: Bump) -> str | None:
    match = _SEMVER.match(version)
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    match bump:
        case 'major':
            return f'{major + 1}.0.0'
        case 'minor':
            return f'{major}.{minor + 1}.0'
        case 'patch':
            return f'{major}.{minor}.{patch + 1}'
        case 'none':
            return version


def version_problem(master: str | None, pr: str | None, bump: Bump) -> str | None:
    """Why the PR's version is not master's version raised by `bump`, or None when it is."""
    if master is None or pr is None:
        return 'could not read the version of master or of the PR'
    expected = bumped(master, bump)
    if expected is None:
        return f'master version {master} is not MAJOR.MINOR.PATCH'
    if pr == expected:
        return None
    return f'version is {pr}, expected {expected} ({bump} bump on master {master})'


def release_tag(version: str, tags: Sequence[str]) -> str | None:
    """The `v*` tag to publish `version` under, or None unless `version` is above every
    MAJOR.MINOR.PATCH `v*` tag: a reverted bump ships as the next patch, never as an old version.
    Tags of another shape are ignored.
    """
    current = _SEMVER.match(version)
    if current is None or f'v{version}' in tags:
        return None
    released = [
        tuple(int(part) for part in match.groups())
        for tag in tags
        if (match := _SEMVER.match(tag.removeprefix('v')))
    ]
    above = not released or tuple(int(part) for part in current.groups()) > max(released)
    return f'v{version}' if above else None


E2E_SKIP_PREFIXES: tuple[str, ...] = (
    'docs/',
    'tests/unit/',
    'tests/browser/',
    'tests/manual/',
    'examples/',
    '.github/',
    '.claude/',
    '.agents/',
    '.githooks/',
)
E2E_SKIP_FILES: frozenset[str] = frozenset(
    {
        'AGENTS.md',
        'CLAUDE.md',
        'README.md',
        'CHANGELOG.md',
        '.coderabbit.yaml',
    }
)


def _is_e2e_skip_path(path: str) -> bool:
    if not path or '..' in path.split('/'):
        return False
    return path in E2E_SKIP_FILES or path.startswith(E2E_SKIP_PREFIXES)


def e2e_required(changed_paths: Sequence[str]) -> bool:
    """Whether `e2e/live` needs a live run: skipped only when every changed path falls inside the
    non-runtime, non-packaging, non-live-e2e allowlist."""
    return any(not _is_e2e_skip_path(path) for path in changed_paths)


# The judge's and the reviewer's structured output


@dataclass(frozen=True)
class Verdict:
    tier: Tier
    bump: Bump
    reason: str
    blocking: tuple[str, ...] = ()


def _tier(value: object) -> Tier | None:
    for tier in TIERS:
        if value == tier:
            return tier
    return None


def _bump(value: object) -> Bump | None:
    for bump in BUMPS:
        if value == bump:
            return bump
    return None


def _strings(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    items = tuple(item for item in value if isinstance(item, str))
    return items if len(items) == len(value) else None


# One Markdown code fence around the whole output, as models without schema enforcement add.
_FENCE = re.compile(r'\A\s*```[a-z]*[ \t]*\n(.*)\n[ \t]*```\s*\Z', re.DOTALL)


def _model_json(text: str | None) -> object:
    """A model's JSON output, unwrapped from one Markdown code fence; None when it is not JSON."""
    text = text or ''
    fenced = _FENCE.match(text)
    try:
        obj: object = json.loads(fenced.group(1) if fenced else text)
    except ValueError:
        return None
    return obj


def parse_verdict(text: str | None) -> Verdict | None:
    """The judge's output, or None when it is missing or malformed."""
    obj = _model_json(text)
    tier, bump, reason = _tier(_get(obj, 'tier')), _bump(_get(obj, 'bump')), _get(obj, 'reason')
    blocking = _strings(_get(obj, 'blocking_findings'))
    if tier is None or bump is None or not isinstance(reason, str) or blocking is None:
        return None
    return Verdict(tier, bump, reason, blocking)


def parse_findings(text: str | None) -> tuple[str, ...] | None:
    """The reviewer's open blocking findings, or None when its output is missing or malformed."""
    return _strings(_get(_model_json(text), 'blocking_findings'))


# The record of the last model run, kept in a PR comment


@dataclass(frozen=True)
class Record:
    """What the models said about the PR's changes with fingerprint `fingerprint`."""

    fingerprint: str
    head_sha: str
    verdict: Verdict
    reviewed: bool = False
    review_blocking: tuple[str, ...] = ()
    comment_id: int | None = field(default=None, compare=False)
    round: int = 1
    model: str = ''
    provider: str = ''
    timestamp: str = ''
    reasons: tuple[str, ...] = ()


def parse_record(comments: object) -> Record | None:
    """The latest record in `GET issues/{n}/comments`. Only the workflow's own comments count."""
    found = None
    for comment in _list(comments):
        body = _str(comment, 'body') or ''
        if _str(comment, 'user', 'login') != RECORD_AUTHOR or not body.startswith(RECORD_MARKER):
            continue
        payload = body[len(RECORD_MARKER) :].split(' -->', 1)[0]
        try:
            obj: object = json.loads(payload)
        except ValueError:
            continue
        verdict = parse_verdict(json.dumps(_get(obj, 'verdict')))
        fp, head = _str(obj, 'fingerprint'), _str(obj, 'head_sha')
        review_blocking = _strings(_get(obj, 'review_blocking'))
        raw_reasons = _get(obj, 'reasons')
        reasons: tuple[str, ...] | None = () if raw_reasons is None else _strings(raw_reasons)
        if (
            verdict is None
            or fp is None
            or head is None
            or review_blocking is None
            or reasons is None
        ):
            continue
        round_num = _int(obj, 'round')
        found = Record(
            fp,
            head,
            verdict,
            _get(obj, 'reviewed') is True,
            review_blocking,
            _int(comment, 'id') or None,
            round=max(round_num, 1),
            model=_str(obj, 'model') or '',
            provider=_str(obj, 'provider') or '',
            timestamp=_str(obj, 'timestamp') or '',
            reasons=reasons,
        )
    return found


def can_reuse(recorded: str | None, current: str | None) -> bool:
    """An earlier result holds while the fingerprint of the PR's own changes is unchanged."""
    return recorded is not None and current is not None and recorded == current


# Approvals


def approval_commit(reviews: object) -> str | None:
    """The head commit of the maintainer's approval, when their latest decisive review approves.

    A comment does not change the decision; a request for changes or a dismissal withdraws it.
    """
    latest: tuple[str, str] | None = None
    for review in _list(reviews):
        state = _str(review, 'state')
        submitted = _str(review, 'submitted_at') or ''
        if _str(review, 'user', 'login') != MAINTAINER or state not in (
            'APPROVED',
            'CHANGES_REQUESTED',
            'DISMISSED',
        ):
            continue
        if latest is None or submitted >= latest[0]:
            commit = _str(review, 'commit_id') if state == 'APPROVED' else None
            latest = (submitted, commit or '')
    return latest[1] or None if latest else None


# The plan before the models run, and the decision after


@dataclass(frozen=True)
class Plan:
    forced_high: tuple[str, ...]
    run_judge: bool
    reuse: Record | None
    since_sha: str | None


def plan(
    pull: Pull,
    record: Record | None,
    fingerprint: str | None,
    *,
    manifests: ManifestFiles | None = None,
) -> Plan:
    """Which model runs this event needs. Untrusted authors get none, and an earlier record is
    reused while the PR's own changes are unchanged, unless it lacks the review a high-risk PR
    needs or has open judge blocking findings (for example a missing PR description section)."""
    forced = tuple(forced_high_reasons(pull, manifests))
    reuse = None
    if record and can_reuse(record.fingerprint, fingerprint) and not record.verdict.blocking:
        high = bool(forced) or record.verdict.tier == 'high'
        reuse = record if record.reviewed or not high else None
    run = pull.trusted and reuse is None
    return Plan(
        forced_high=forced,
        run_judge=run,
        reuse=reuse,
        since_sha=record.head_sha if run and record and record.reviewed else None,
    )


@dataclass(frozen=True)
class Facts:
    pull: Pull
    master_version: str | None
    pr_version: str | None
    verdict: Verdict | None
    # None when the high-risk review did not run or its output was missing.
    review_blocking: tuple[str, ...] | None
    approval_fingerprint: str | None
    fingerprint: str | None
    manifests: ManifestFiles = field(default_factory=ManifestFiles)


@dataclass(frozen=True)
class Decision:
    passed: bool
    tier: Tier
    bump: Bump | None
    reasons: tuple[str, ...]
    problems: tuple[str, ...]
    peer_override: bool = False


def _apply_override(
    overridable: Sequence[str],
    approved: bool,
    reasons: list[str],
    problems: list[str],
) -> None:
    if approved:
        reasons.extend(f'overridden by maintainer approval: {item}' for item in overridable)
    else:
        problems.extend(overridable)


def decide(facts: Facts) -> Decision:
    """Whether the `review` check passes, and why."""
    forced = forced_high_reasons(facts.pull, facts.manifests)
    verdict = facts.verdict
    problems: list[str] = []
    overridable: list[str] = []
    reasons = list(forced)
    if verdict is not None:
        reasons.append(f'judge: {verdict.tier} risk, {verdict.bump} bump. {verdict.reason}')
        overridable.extend(f'judge: {finding}' for finding in verdict.blocking)
        problem = version_problem(facts.master_version, facts.pr_version, verdict.bump)
        if problem:
            overridable.append(problem)
    elif facts.pull.trusted:
        problems.append('the judge gave no verdict')
    tier: Tier = 'high' if forced or (verdict and verdict.tier == 'high') else 'low'

    approved = can_reuse(facts.approval_fingerprint, facts.fingerprint)
    if tier == 'high':
        if facts.pull.trusted:
            if facts.review_blocking is None:
                problems.append('the high-risk review gave no result')
            else:
                overridable.extend(f'review: {finding}' for finding in facts.review_blocking)
        if not approved:
            problems.append(
                'high risk: waiting for the maintainer to approve these changes'
                if facts.approval_fingerprint is None
                else 'high risk: the maintainer approved different changes'
            )
    _apply_override(overridable, approved, reasons, problems)
    passed = not problems
    return Decision(
        passed=passed,
        tier=tier,
        bump=verdict.bump if verdict else None,
        reasons=tuple(reasons),
        problems=tuple(problems),
        peer_override=approved and passed,
    )


def render_summary(decision: Decision, fingerprint: str | None) -> str:
    lines = [
        f'### Review: {"passed" if decision.passed else "failed"}',
        '',
        f'- **Tier:** {decision.tier}',
        f'- **Bump:** {decision.bump or "unknown"}',
        f'- **Fingerprint:** `{fingerprint or "none"}`',
        '',
        '**Reasons**',
        *(f'- {reason}' for reason in decision.reasons or ('none',)),
    ]
    if decision.problems:
        lines += ['', '**Blocking**', *(f'- {problem}' for problem in decision.problems)]
    return '\n'.join(lines) + '\n'


def render_record(record: Record, summary: str) -> str:
    payload = {
        'fingerprint': record.fingerprint,
        'head_sha': record.head_sha,
        'verdict': {
            'tier': record.verdict.tier,
            'bump': record.verdict.bump,
            'reason': record.verdict.reason,
            'blocking_findings': list(record.verdict.blocking),
        },
        'reviewed': record.reviewed,
        'review_blocking': list(record.review_blocking),
        'round': record.round,
        'model': record.model,
        'provider': record.provider,
        'timestamp': record.timestamp,
        'reasons': list(record.reasons),
    }
    return f'{RECORD_MARKER}{json.dumps(payload)} -->\n{summary}'


# The local peer review (`review/peer`) and the live e2e run (`e2e/live`)

PEER_MARKER = '<!-- peer-review '
LEGACY_PEER_MARKER = '<!-- neon-review '
ROUND_CAP = 5
STATUS_LIMIT = 140
StatusState = Literal['success', 'failure']


def parse_peer_review(text: str | None) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """Blocking findings and suggestions of a `claude -p --output-format json --json-schema` run,
    or None when the run failed or its structured output is missing or malformed."""
    try:
        obj: object = json.loads(text or '')
    except ValueError:
        return None
    if (
        _get(obj, 'type') != 'result'
        or _get(obj, 'subtype') != 'success'
        or _get(obj, 'is_error') is not False
    ):
        return None
    blocking = _strings(_get(obj, 'structured_output', 'blocking_findings'))
    suggestions = _strings(_get(obj, 'structured_output', 'suggestions'))
    if blocking is None:
        return None
    return blocking, suggestions or ()


@dataclass(frozen=True)
class PeerRecord:
    """What the peer reviewer found in round `round`, on the changes with `fingerprint`."""

    fingerprint: str
    head_sha: str
    round: int
    blocking: tuple[str, ...]
    suggestions: tuple[str, ...] = ()
    model: str = ''
    provider: str = ''
    timestamp: str = ''
    reasons: tuple[str, ...] = ()
    url: str | None = field(default=None, compare=False)


def _strip_peer_marker(body: str) -> str | None:
    for marker in (PEER_MARKER, LEGACY_PEER_MARKER):
        if body.startswith(marker):
            return body[len(marker) :].split(' -->', 1)[0]
    return None


def parse_peer_records(comments: object) -> list[PeerRecord]:
    """All peer-review records in `GET issues/{n}/comments`, posted by a trusted author.

    Accepts both `<!-- peer-review ... -->` and legacy `<!-- neon-review ... -->` records.
    """
    records: list[PeerRecord] = []
    for comment in _list(comments):
        if _str(comment, 'user', 'login') not in TRUSTED_AUTHORS:
            continue
        payload = _strip_peer_marker(_str(comment, 'body') or '')
        if payload is None:
            continue
        try:
            obj: object = json.loads(payload)
        except ValueError:
            continue
        fp, head = _str(obj, 'fingerprint'), _str(obj, 'head_sha')
        blocking, number = _strings(_get(obj, 'blocking')), _int(obj, 'round')
        raw_suggestions = _get(obj, 'suggestions')
        suggestions: tuple[str, ...] | None = (
            () if raw_suggestions is None else _strings(raw_suggestions)
        )
        raw_reasons = _get(obj, 'reasons')
        reasons: tuple[str, ...] | None = () if raw_reasons is None else _strings(raw_reasons)
        if (
            fp is None
            or head is None
            or blocking is None
            or suggestions is None
            or reasons is None
            or number < 1
        ):
            continue
        records.append(
            PeerRecord(
                fp,
                head,
                number,
                blocking,
                suggestions=suggestions,
                model=_str(obj, 'model') or '',
                provider=_str(obj, 'provider') or '',
                timestamp=_str(obj, 'timestamp') or '',
                reasons=reasons,
                url=_str(comment, 'html_url'),
            )
        )
    return records


def prior_peer_suggestions(records: Sequence[PeerRecord]) -> tuple[str, ...]:
    """Deduplicated suggestions across prior peer-review rounds, in chronological order."""
    return tuple(dict.fromkeys(item for record in records for item in record.suggestions))


def render_peer_comment(record: PeerRecord) -> str:
    payload = {
        'fingerprint': record.fingerprint,
        'head_sha': record.head_sha,
        'round': record.round,
        'blocking': list(record.blocking),
        'suggestions': list(record.suggestions),
        'model': record.model,
        'provider': record.provider,
        'timestamp': record.timestamp,
        'reasons': list(record.reasons),
    }
    lines = [
        f'{PEER_MARKER}{json.dumps(payload)} -->',
        f'### Peer review, round {record.round}',
        '',
        f'Commit {record.head_sha}, fingerprint `{record.fingerprint}`.',
        '',
        '**Blocking**',
        *(f'- {finding}' for finding in record.blocking or ('none',)),
        '',
        '**Suggestions**',
        *(f'- {finding}' for finding in record.suggestions or ('none',)),
    ]
    status = peer_status(record.fingerprint, record.round, record.blocking)
    if status.escalate:
        lines += ['', f'@{MAINTAINER}: blocking findings are still open after {ROUND_CAP} rounds.']
    return '\n'.join(lines) + '\n'


@dataclass(frozen=True)
class PeerPlan:
    reuse: PeerRecord | None
    round: int
    since_sha: str | None


def peer_plan(record: PeerRecord | None, fingerprint: str | None) -> PeerPlan:
    """Reuse the last review while the PR's own changes are unchanged; otherwise review the next
    round, only what came after the last reviewed commit."""
    if record is None:
        return PeerPlan(None, 1, None)
    if can_reuse(record.fingerprint, fingerprint):
        return PeerPlan(record, record.round, None)
    return PeerPlan(None, record.round + 1, record.head_sha)


@dataclass(frozen=True)
class PeerStatus:
    state: StatusState
    description: str
    escalate: bool


def _description(text: str) -> str:
    return text if len(text) <= STATUS_LIMIT else text[: STATUS_LIMIT - 1] + '…'


def peer_override_description(fingerprint: str) -> str:
    return _description(f'approved by maintainer · fp={fingerprint}')


def peer_status(fingerprint: str, round: int, blocking: Sequence[str]) -> PeerStatus:
    """`review/peer`: green only with no blocking findings; from round 5 a red one goes to the
    maintainer."""
    escalate = bool(blocking) and round >= ROUND_CAP
    summary = f'{len(blocking)} blocking' if blocking else 'no blocking findings'
    if escalate:
        summary += ', for the maintainer'
    return PeerStatus(
        'failure' if blocking else 'success',
        _description(f'round {round} · {summary} · fp={fingerprint}'),
        escalate,
    )


def e2e_passed(junit_xml: str) -> bool:
    """A live run passes only when tests ran and none failed, errored or skipped: the suite skips
    itself without a session."""
    totals = {'tests': 0, 'failures': 0, 'errors': 0, 'skipped': 0}
    try:
        root = ElementTree.fromstring(junit_xml)
    except ElementTree.ParseError:
        return False
    for suite in root.iter('testsuite'):
        for key in totals:
            totals[key] += int(suite.get(key) or 0)
    return totals['tests'] > 0 and totals['failures'] + totals['errors'] + totals['skipped'] == 0


def e2e_description(fingerprint: str) -> str:
    return _description(f'live suite passed · fp={fingerprint}')


def find_e2e_pass(statuses: object, fingerprint: str | None) -> str | None:
    """The description of an `e2e/live` pass on the changes with `fingerprint`, posted by the bot
    or the maintainer, among the statuses of the PR's commits."""
    if fingerprint is None:
        return None
    for entry in _list(statuses):
        description = _str(entry, 'description') or ''
        if (
            _str(entry, 'context') == 'e2e/live'
            and _str(entry, 'state') == 'success'
            and _str(entry, 'creator', 'login') in TRUSTED_AUTHORS
            and description.endswith(f'fp={fingerprint}')
        ):
            return description
    return None


# I/O: git and the command line


_NORMALIZED_FILES: tuple[tuple[str, Callable[[str], str]], ...] = (
    ('pyproject.toml', normalize_pyproject),
    ('uv.lock', normalize_uv_lock),
)
_CHANGELOG_DIFF_LINE = re.compile(r'^([+-])## \[\d+\.\d+\.\d+\](?: - \d{4}-\d{2}-\d{2})?$')


def _normalize_changelog_diff(diff: str) -> str:
    """Normalizes Keep a Changelog version headings in a `git diff -U0` of `CHANGELOG.md`.

    Diffing before normalizing keeps each existing heading distinct so git anchors the inserted
    release block identically even after master adds another release above the previous one.
    """
    out: list[str] = []
    for line in diff.splitlines(keepends=True):
        content, eol = _split_eol(line)
        match = _CHANGELOG_DIFF_LINE.match(content)
        if match:
            out.append(f'{match.group(1)}{_CHANGELOG_SENTINEL}{eol}')
        else:
            out.append(line)
    return ''.join(out)


def _git_show_optional(rev: str, path: str) -> str | None:
    exists = subprocess.run(
        ['git', 'cat-file', '-e', f'{rev}:{path}'], check=False, capture_output=True, text=True
    )
    if exists.returncode != 0:
        return None
    return _git('show', f'{rev}:{path}')


def _normalized_file_diff(
    merge_base: str, head: str, path: str, normalizer: Callable[[str], str]
) -> str:
    base_text = _git_show_optional(merge_base, path)
    head_text = _git_show_optional(head, path)
    if base_text is None and head_text is None:
        return ''
    norm_base = normalizer(base_text) if base_text is not None else ''
    norm_head = normalizer(head_text) if head_text is not None else ''
    if norm_base == norm_head:
        return ''
    hunks = list(
        difflib.unified_diff(
            norm_base.splitlines(keepends=True),
            norm_head.splitlines(keepends=True),
            fromfile=f'a/{path}',
            tofile=f'b/{path}',
            n=0,
        )
    )
    if not hunks:
        return ''
    text = f'diff --git a/{path} b/{path}\n' + ''.join(hunks)
    return text if text.endswith('\n') else text + '\n'


def fingerprint(base: str, head: str = 'HEAD') -> str:
    """Patch-id of the PR's own changes, independent of the base commit and version renumbering.

    Zero context lines keep it stable when master changes lines next to the PR's hunks. Only
    `[project].version` in `pyproject.toml`, this package's own `version` in `uv.lock`, and
    Keep a Changelog version headings in `CHANGELOG.md` are normalized before hashing. Raises
    CalledProcessError when git cannot compute it, for example when `head` was force-pushed away.
    """
    merge_base = _git('merge-base', base, head).strip()
    excluded = [*(f':!{path}' for path, _ in _NORMALIZED_FILES), ':!CHANGELOG.md']
    diff_flags = ('diff', '-U0', '--no-color', '--no-ext-diff', '--binary', '--no-renames')
    parts = [_git(*diff_flags, merge_base, head, '--', '.', *excluded)]
    for path, normalizer in _NORMALIZED_FILES:
        section = _normalized_file_diff(merge_base, head, path, normalizer)
        if section:
            parts.append(section)
    changelog_diff = _git(*diff_flags, merge_base, head, '--', 'CHANGELOG.md')
    if changelog_diff:
        parts.append(_normalize_changelog_diff(changelog_diff))
    out = subprocess.run(
        ['git', 'patch-id', '--stable'],
        input=''.join(parts),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split()[0][:12] if out.strip() else 'empty'


def _git(*args: str) -> str:
    return subprocess.run(['git', *args], capture_output=True, text=True, check=True).stdout


def _read_json(path: str) -> object:
    obj: object = json.loads(Path(path).read_text())
    return obj


def _output(**values: str) -> None:
    target = os.environ.get('GITHUB_OUTPUT')
    text = ''.join(f'{key}={value}\n' for key, value in values.items())
    if target:
        with Path(target).open('a') as out:
            out.write(text)
    else:
        sys.stdout.write(text)


def _read_optional_text(path: str) -> str | None:
    if not path:
        return None
    file = Path(path)
    return file.read_text() if file.is_file() else None


def _plan_command(args: argparse.Namespace) -> int:
    pull = parse_pull(_read_json(args.pull))
    fp = args.fingerprint or None
    record = parse_record(_read_json(args.comments))
    manifests = ManifestFiles(
        base_pyproject=_read_optional_text(args.base_pyproject),
        pr_pyproject=_read_optional_text(args.pr_pyproject),
        base_lock=_read_optional_text(args.base_lock),
        pr_lock=_read_optional_text(args.pr_lock),
    )
    result = plan(pull, record, fp, manifests=manifests)
    _output(
        record_comment_id=str(record.comment_id) if record and record.comment_id else '',
        run_judge=str(result.run_judge).lower(),
        forced_high=str(bool(result.forced_high)).lower(),
        since_sha=result.since_sha or '',
    )
    return 0


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _decide_command(args: argparse.Namespace) -> int:
    pull = parse_pull(_read_json(args.pull))
    fp = args.fingerprint or None
    record = parse_record(_read_json(args.comments))
    master_pyproject = _read_optional_text(args.master_pyproject)
    pr_pyproject = _read_optional_text(args.pr_pyproject)
    manifests = ManifestFiles(
        base_pyproject=(
            _read_optional_text(args.base_pyproject) if args.base_pyproject else master_pyproject
        ),
        pr_pyproject=pr_pyproject,
        base_lock=_read_optional_text(args.base_lock),
        pr_lock=_read_optional_text(args.pr_lock),
    )
    reused = plan(pull, record, fp, manifests=manifests).reuse
    if reused:
        verdict: Verdict | None = reused.verdict
        review = reused.review_blocking if reused.reviewed else None
    else:
        verdict = parse_verdict(os.environ.get('JUDGE')) if args.judge_ran else None
        review = parse_findings(os.environ.get('REVIEWER')) if args.reviewer_ran else None
    decision = decide(
        Facts(
            pull=pull,
            master_version=read_version(master_pyproject) if master_pyproject is not None else None,
            pr_version=read_version(pr_pyproject) if pr_pyproject is not None else None,
            verdict=verdict,
            review_blocking=review,
            approval_fingerprint=args.approval_fingerprint or None,
            fingerprint=fp,
            manifests=manifests,
        )
    )
    summary = render_summary(decision, fp)
    if reused:
        summary += "\nModel results reused: the PR's own changes are unchanged since they ran.\n"
    summary_path = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary_path:
        with Path(summary_path).open('a') as out:
            out.write(summary)
    sys.stdout.write(summary)
    if verdict is not None and fp is not None:
        new_record = Record(
            fp,
            pull.head_sha,
            verdict,
            review is not None,
            review or (),
            record.comment_id if record else None,
            round=reused.round if reused else ((record.round + 1) if record else 1),
            model=reused.model if reused else args.model,
            provider=reused.provider if reused else args.provider,
            timestamp=reused.timestamp if reused else (args.timestamp or _utc_now()),
            reasons=decision.reasons,
        )
        Path(args.record_out).write_text(render_record(new_record, summary))
    _output(
        peer_override=str(decision.peer_override).lower(),
        peer_override_description=(
            peer_override_description(fp) if decision.peer_override and fp else ''
        ),
    )
    return 0 if decision.passed else 1


def _approval_commit_command(args: argparse.Namespace) -> int:
    _output(approval_commit=approval_commit(_read_json(args.reviews)) or '')
    return 0


def _fingerprint_command(args: argparse.Namespace) -> int:
    try:
        value = fingerprint(args.base, args.head)
    except subprocess.CalledProcessError as error:
        sys.stderr.write(f'git could not compute the fingerprint: {error.stderr or error}\n')
        return 1
    _output(fingerprint=value)
    return 0


def _peer_plan_command(args: argparse.Namespace) -> int:
    records = parse_peer_records(_read_json(args.comments))
    record = records[-1] if records else None
    planned = peer_plan(record, args.fingerprint or None)
    reused = planned.reuse
    status = peer_status(reused.fingerprint, reused.round, reused.blocking) if reused else None
    _output(
        reuse=str(reused is not None).lower(),
        round=str(planned.round),
        since_sha=planned.since_sha or '',
        state=status.state if status else '',
        description=status.description if status else '',
        escalate=str(bool(status and status.escalate)).lower(),
        url=(reused.url or '') if reused else '',
        previous=json.dumps(list(record.blocking) if record else []),
        previous_suggestions=json.dumps(list(prior_peer_suggestions(records))),
    )
    return 0


def _peer_result_command(args: argparse.Namespace) -> int:
    peer_output = Path(args.peer_output)
    review = parse_peer_review(peer_output.read_text() if peer_output.is_file() else None)
    if review is None:
        _output(state='error', description='the peer review could not run', escalate='false')
        return 0
    blocking, suggestions = review
    status = peer_status(args.fingerprint, args.round, blocking)
    reasons: tuple[str, ...] = (
        (
            *blocking,
            *((f'escalated to @{MAINTAINER} after {ROUND_CAP} rounds',) if status.escalate else ()),
        )
        if blocking
        else ('no blocking findings',)
    )
    record = PeerRecord(
        args.fingerprint,
        args.head,
        args.round,
        blocking,
        suggestions=suggestions,
        model=args.model,
        provider=args.provider,
        timestamp=args.timestamp or _utc_now(),
        reasons=reasons,
    )
    Path(args.comment_out).write_text(render_peer_comment(record))
    _output(
        state=status.state, description=status.description, escalate=str(status.escalate).lower()
    )
    return 0


def _e2e_reuse_command(args: argparse.Namespace) -> int:
    _output(description=find_e2e_pass(_read_json(args.statuses), args.fingerprint or None) or '')
    return 0


def _e2e_result_command(args: argparse.Namespace) -> int:
    junit = Path(args.junit)
    passed = junit.is_file() and e2e_passed(junit.read_text())
    _output(passed=str(passed).lower(), description=e2e_description(args.fingerprint))
    return 0


def _e2e_required_command(args: argparse.Namespace) -> int:
    paths = [line for line in Path(args.changed_files).read_text().splitlines() if line.strip()]
    _output(required=str(e2e_required(paths)).lower())
    return 0


def _release_tag_command(args: argparse.Namespace) -> int:
    version = read_version(Path(args.pyproject).read_text())
    if version is None:
        sys.stderr.write(f'no [project] version in {args.pyproject}\n')
        return 1
    tag = release_tag(version, _git('tag', '--list', 'v*').split())
    _output(tag=tag or '')
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0] if __doc__ else None)
    commands = parser.add_subparsers(required=True)
    for name, handler in (('plan', _plan_command), ('decide', _decide_command)):
        command = commands.add_parser(name)
        command.set_defaults(handler=handler)
        for option in ('--pull', '--comments'):
            command.add_argument(option, required=True)
        for option in ('--fingerprint', '--base-pyproject', '--base-lock', '--pr-lock'):
            command.add_argument(option, default='')
    commands.choices['plan'].add_argument('--pr-pyproject', default='')
    decide_parser = commands.choices['decide']
    for option in ('--master-pyproject', '--pr-pyproject', '--record-out'):
        decide_parser.add_argument(option, required=True)
    decide_parser.add_argument('--approval-fingerprint', default='')
    decide_parser.add_argument('--judge-ran', action='store_true')
    decide_parser.add_argument('--reviewer-ran', action='store_true')
    decide_parser.add_argument('--model', default=DEFAULT_CI_MODEL)
    decide_parser.add_argument('--provider', default=DEFAULT_CI_PROVIDER)
    decide_parser.add_argument('--timestamp', default='')
    approval = commands.add_parser('approval-commit')
    approval.set_defaults(handler=_approval_commit_command)
    approval.add_argument('--reviews', required=True)
    fp_parser = commands.add_parser('fingerprint')
    fp_parser.set_defaults(handler=_fingerprint_command)
    fp_parser.add_argument('--base', required=True)
    fp_parser.add_argument('--head', default='HEAD')
    peer = commands.add_parser('peer-plan')
    peer.set_defaults(handler=_peer_plan_command)
    peer.add_argument('--comments', required=True)
    peer.add_argument('--fingerprint', default='')
    result = commands.add_parser('peer-result')
    result.set_defaults(handler=_peer_result_command)
    for option in ('--peer-output', '--fingerprint', '--head', '--comment-out'):
        result.add_argument(option, required=True)
    result.add_argument('--round', type=int, required=True)
    result.add_argument('--model', default=DEFAULT_PEER_MODEL)
    result.add_argument('--provider', default=DEFAULT_PEER_PROVIDER)
    result.add_argument('--timestamp', default='')
    reuse = commands.add_parser('e2e-reuse')
    reuse.set_defaults(handler=_e2e_reuse_command)
    reuse.add_argument('--statuses', required=True)
    reuse.add_argument('--fingerprint', default='')
    e2e = commands.add_parser('e2e-result')
    e2e.set_defaults(handler=_e2e_result_command)
    for option in ('--junit', '--fingerprint'):
        e2e.add_argument(option, required=True)
    required = commands.add_parser('e2e-required')
    required.set_defaults(handler=_e2e_required_command)
    required.add_argument('--changed-files', required=True)
    release = commands.add_parser('release-tag')
    release.set_defaults(handler=_release_tag_command)
    release.add_argument('--pyproject', required=True)
    args = parser.parse_args(argv)
    handler = args.handler
    if not callable(handler):
        raise TypeError('no command handler')
    result = handler(args)
    return result if isinstance(result, int) else 1


if __name__ == '__main__':
    sys.exit(main())
