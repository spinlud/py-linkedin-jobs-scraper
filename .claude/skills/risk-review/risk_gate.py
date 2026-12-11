"""Risk gate: turns facts about a PR into the verdict of the `review` check.

The decision functions are pure: they take `gh api` JSON, the judge's structured output, versions
and fingerprints, and return decisions. The I/O sits at the bottom of the file: `fingerprint` runs
git, and `main` is the command the `review` workflow calls.

Usage (each JSON argument is a file holding `gh api` output):
  risk_gate.py plan --pull P --files F --comments C --fingerprint FP
  risk_gate.py decide --pull P --files F --comments C --reviews R --fingerprint FP
      --approval-fingerprint AFP --master-pyproject M --pr-pyproject H
      [--judge-ran] [--reviewer-ran]   (judge and reviewer output in $JUDGE and $REVIEWER)
  risk_gate.py fingerprint --base REF [--head REF]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

MAINTAINER = 'spinlud'
BOT = 'spinlud-bot'
TRUSTED_AUTHORS = frozenset({MAINTAINER, BOT})
SIZE_LIMIT = 1000
# Author of the record comment: the workflow posts it with GITHUB_TOKEN.
RECORD_AUTHOR = 'github-actions[bot]'
RECORD_MARKER = '<!-- risk-review '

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


def _is_excluded(path: str) -> bool:
    return (
        path.startswith(('tests/', 'docs/'))
        or path.endswith('.md')
        or path in ('uv.lock', 'CHANGELOG.md')
    )


def counted_lines(files: object) -> int:
    """Changed lines of `GET pulls/{n}/files`, without tests, the lockfile, the CHANGELOG and
    docs (`docs/` and every Markdown file)."""
    return sum(
        _int(entry, 'additions') + _int(entry, 'deletions')
        for entry in _list(files)
        if not _is_excluded(_str(entry, 'filename') or '')
    )


def forced_high_reasons(pull: Pull, files: object) -> list[str]:
    """The high-risk triggers decided without a model."""
    reasons = []
    if not pull.trusted:
        who = 'a fork' if pull.is_fork else f'@{pull.author}'
        reasons.append(f'author is {who}, not the bot or the maintainer')
    size = counted_lines(files)
    if size > SIZE_LIMIT:
        reasons.append(f'{size} changed lines outside tests, lockfile, CHANGELOG and docs')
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


def parse_verdict(text: str | None) -> Verdict | None:
    """The judge's structured output, or None when it is missing or malformed."""
    try:
        obj: object = json.loads(text or '')
    except ValueError:
        return None
    tier, bump, reason = _tier(_get(obj, 'tier')), _bump(_get(obj, 'bump')), _get(obj, 'reason')
    blocking = _strings(_get(obj, 'blocking_findings'))
    if tier is None or bump is None or not isinstance(reason, str) or blocking is None:
        return None
    return Verdict(tier, bump, reason, blocking)


def parse_findings(text: str | None) -> tuple[str, ...] | None:
    """The reviewer's open blocking findings, or None when its output is missing or malformed."""
    try:
        obj: object = json.loads(text or '')
    except ValueError:
        return None
    return _strings(_get(obj, 'blocking_findings'))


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
        if verdict is None or fp is None or head is None or review_blocking is None:
            continue
        found = Record(
            fp,
            head,
            verdict,
            _get(obj, 'reviewed') is True,
            review_blocking,
            _int(comment, 'id') or None,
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
    run_reviewer_if_low: bool
    reuse: Record | None
    since_sha: str | None


def plan(pull: Pull, files: object, record: Record | None, fingerprint: str | None) -> Plan:
    """Which model runs this event needs. Untrusted authors get none, and an earlier record is
    reused while the PR's own changes are unchanged, unless it lacks the review a high-risk PR
    needs."""
    forced = tuple(forced_high_reasons(pull, files))
    reuse = None
    if record and can_reuse(record.fingerprint, fingerprint):
        high = bool(forced) or record.verdict.tier == 'high'
        reuse = record if record.reviewed or not high else None
    run = pull.trusted and reuse is None
    return Plan(
        forced_high=forced,
        run_judge=run,
        run_reviewer_if_low=run and bool(forced),
        reuse=reuse,
        since_sha=record.head_sha if run and record and record.reviewed else None,
    )


@dataclass(frozen=True)
class Facts:
    pull: Pull
    files: object
    master_version: str | None
    pr_version: str | None
    verdict: Verdict | None
    # None when the high-risk review did not run or its output was missing.
    review_blocking: tuple[str, ...] | None
    approval_fingerprint: str | None
    fingerprint: str | None


@dataclass(frozen=True)
class Decision:
    passed: bool
    tier: Tier
    bump: Bump | None
    reasons: tuple[str, ...]
    problems: tuple[str, ...]


def decide(facts: Facts) -> Decision:
    """Whether the `review` check passes, and why."""
    forced = forced_high_reasons(facts.pull, facts.files)
    verdict = facts.verdict
    problems: list[str] = []
    reasons = list(forced)
    if verdict is not None:
        reasons.append(f'judge: {verdict.tier} risk, {verdict.bump} bump. {verdict.reason}')
        problems.extend(f'judge: {finding}' for finding in verdict.blocking)
        problem = version_problem(facts.master_version, facts.pr_version, verdict.bump)
        if problem:
            problems.append(problem)
    elif facts.pull.trusted:
        problems.append('the judge gave no verdict')
    tier: Tier = 'high' if forced or (verdict and verdict.tier == 'high') else 'low'

    approved = can_reuse(facts.approval_fingerprint, facts.fingerprint)
    if tier == 'high':
        if facts.pull.trusted:
            if facts.review_blocking is None:
                problems.append('the high-risk review gave no result')
            else:
                problems.extend(f'review: {finding}' for finding in facts.review_blocking)
        if not approved:
            problems.append(
                'high risk: waiting for the maintainer to approve these changes'
                if facts.approval_fingerprint is None
                else 'high risk: the maintainer approved different changes'
            )
    return Decision(
        passed=not problems,
        tier=tier,
        bump=verdict.bump if verdict else None,
        reasons=tuple(reasons),
        problems=tuple(problems),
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
    }
    return f'{RECORD_MARKER}{json.dumps(payload)} -->\n{summary}'


# I/O: git and the command line


def fingerprint(base: str, head: str = 'HEAD') -> str | None:
    """Patch-id of the PR's own changes, independent of the base commit.

    Zero context lines keep it stable when master changes lines next to the PR's hunks. None
    when git cannot compute it, for example when `head` was force-pushed away.
    """
    try:
        merge_base = _git('merge-base', base, head).strip()
        diff = _git(
            'diff', '-U0', '--no-color', '--no-ext-diff', '--binary', '--no-renames',
            merge_base, head,
        )  # fmt: skip
        out = subprocess.run(
            ['git', 'patch-id', '--stable'], input=diff, capture_output=True, text=True, check=True
        ).stdout
    except subprocess.CalledProcessError:
        return None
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


def _plan_command(args: argparse.Namespace) -> int:
    pull = parse_pull(_read_json(args.pull))
    fp = args.fingerprint or None
    record = parse_record(_read_json(args.comments))
    result = plan(pull, _read_json(args.files), record, fp)
    _output(
        record_comment_id=str(record.comment_id) if record and record.comment_id else '',
        run_judge=str(result.run_judge).lower(),
        run_reviewer_if_low=str(result.run_reviewer_if_low).lower(),
        since_sha=result.since_sha or '',
    )
    return 0


def _decide_command(args: argparse.Namespace) -> int:
    pull = parse_pull(_read_json(args.pull))
    files = _read_json(args.files)
    fp = args.fingerprint or None
    record = parse_record(_read_json(args.comments))
    reused = plan(pull, files, record, fp).reuse
    if reused:
        verdict: Verdict | None = reused.verdict
        review = reused.review_blocking if reused.reviewed else None
    else:
        verdict = parse_verdict(os.environ.get('JUDGE')) if args.judge_ran else None
        review = parse_findings(os.environ.get('REVIEWER')) if args.reviewer_ran else None
    decision = decide(
        Facts(
            pull=pull,
            files=files,
            master_version=read_version(Path(args.master_pyproject).read_text()),
            pr_version=read_version(Path(args.pr_pyproject).read_text()),
            verdict=verdict,
            review_blocking=review,
            approval_fingerprint=args.approval_fingerprint or None,
            fingerprint=fp,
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
        )
        Path(args.record_out).write_text(render_record(new_record, summary))
    return 0 if decision.passed else 1


def _approval_commit_command(args: argparse.Namespace) -> int:
    _output(approval_commit=approval_commit(_read_json(args.reviews)) or '')
    return 0


def _fingerprint_command(args: argparse.Namespace) -> int:
    _output(fingerprint=fingerprint(args.base, args.head) or '')
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0] if __doc__ else None)
    commands = parser.add_subparsers(required=True)
    for name, handler in (('plan', _plan_command), ('decide', _decide_command)):
        command = commands.add_parser(name)
        command.set_defaults(handler=handler)
        for option in ('--pull', '--files', '--comments'):
            command.add_argument(option, required=True)
        command.add_argument('--fingerprint', default='')
    decide_parser = commands.choices['decide']
    for option in ('--master-pyproject', '--pr-pyproject', '--record-out'):
        decide_parser.add_argument(option, required=True)
    decide_parser.add_argument('--approval-fingerprint', default='')
    decide_parser.add_argument('--judge-ran', action='store_true')
    decide_parser.add_argument('--reviewer-ran', action='store_true')
    approval = commands.add_parser('approval-commit')
    approval.set_defaults(handler=_approval_commit_command)
    approval.add_argument('--reviews', required=True)
    fp_parser = commands.add_parser('fingerprint')
    fp_parser.set_defaults(handler=_fingerprint_command)
    fp_parser.add_argument('--base', required=True)
    fp_parser.add_argument('--head', default='HEAD')
    args = parser.parse_args(argv)
    handler = args.handler
    if not callable(handler):
        raise TypeError('no command handler')
    result = handler(args)
    return result if isinstance(result, int) else 1


if __name__ == '__main__':
    sys.exit(main())
