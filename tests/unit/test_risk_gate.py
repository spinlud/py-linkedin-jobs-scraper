"""Tests for the risk gate's decision functions, the seam between the `review` workflow and the
verdict of its check.

Every PR input is `gh api` JSON captured from this repo's PRs (`fixtures/risk_review/`, trimmed
to the fields the gate reads). No PR in the repo has an approval yet, so approvals are built from
the shape of a captured review. Fingerprints are opaque strings here: the gate only compares them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from risk_gate import (
    Bump,
    Facts,
    Pull,
    Record,
    Verdict,
    approval_commit,
    decide,
    main,
    parse_pull,
    parse_record,
    parse_verdict,
    plan,
    read_version,
    release_tag,
    version_problem,
)

FIXTURES = Path(__file__).parent / 'fixtures' / 'risk_review'


def load(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def pull(pr: int) -> Pull:
    return parse_pull(load(f'pr-{pr}-pull.json'))


def files(pr: int) -> object:
    return load(f'pr-{pr}-files.json')


def file_entry(filename: str, additions: int) -> dict[str, object]:
    return {
        'filename': filename,
        'status': 'modified',
        'additions': additions,
        'deletions': 0,
        'changes': additions,
    }


def review(user: str, state: str, commit: str, submitted: str) -> dict[str, object]:
    """A review in the shape of `pr-205-reviews.json`, with another author, state and commit."""
    captured = load('pr-205-reviews.json')
    assert isinstance(captured, list)
    first = captured[0]
    assert isinstance(first, dict)
    return {
        **first,
        'user': {**first['user'], 'login': user},
        'state': state,
        'commit_id': commit,
        'submitted_at': submitted,
    }


LOW_PATCH = Verdict('low', 'patch', 'a fix with a failing-first test')
HIGH_MAJOR = Verdict('high', 'major', 'removes chrome_options')


def facts(
    pr: int = 205,
    *,
    verdict: Verdict | None = LOW_PATCH,
    master: str = '10.0.2',
    version: str = '10.0.3',
    review_blocking: tuple[str, ...] | None = None,
    approval_fp: str | None = None,
    fp: str = 'fp-a',
    changed: object = None,
) -> Facts:
    return Facts(
        pull=pull(pr),
        files=files(pr) if changed is None else changed,
        master_version=master,
        pr_version=version,
        verdict=verdict,
        review_blocking=review_blocking,
        approval_fingerprint=approval_fp,
        fingerprint=fp,
    )


# Authors


@pytest.mark.parametrize(
    'pr, trusted',
    [(206, True), (99, False), (72, False)],
    ids=['maintainer', 'fork-sghiaseddin', 'fork-nibomed'],
)
def test_only_the_bot_and_the_maintainer_are_trusted(pr: int, trusted: bool) -> None:
    assert pull(pr).trusted is trusted


@pytest.mark.parametrize('login, trusted', [('spinlud-bot', True), ('sghiaseddin', False)])
def test_a_same_repo_branch_is_trusted_only_for_the_bot_or_the_maintainer(
    login: str, trusted: bool
) -> None:
    captured = load('pr-206-pull.json')
    assert isinstance(captured, dict)
    assert parse_pull({**captured, 'user': {'login': login}}).trusted is trusted


def test_a_fork_pr_is_high_risk_with_no_model_run_and_waits_for_the_maintainer() -> None:
    planned = plan(pull(99), files(99), None, 'fp-a')
    assert planned.forced_high
    assert not planned.run_judge

    decision = decide(facts(99, verdict=None))
    assert decision.tier == 'high'
    assert not decision.passed
    assert decision.problems == ('high risk: waiting for the maintainer to approve these changes',)


def test_a_fork_pr_the_maintainer_approved_passes() -> None:
    decision = decide(facts(99, verdict=None, approval_fp='fp-a', fp='fp-a'))
    assert decision.passed


# Size


@pytest.mark.parametrize('pr, tier', [(206, 'low'), (205, 'low'), (196, 'high'), (189, 'high')])
def test_captured_prs_are_sized_without_tests_lockfile_changelog_and_docs(
    pr: int, tier: str
) -> None:
    # Counted lines: #206 2, #205 122 (685 in total), #196 1213, #189 3167.
    assert decide(facts(pr, approval_fp='fp-a')).tier == tier


@pytest.mark.parametrize(
    'path', ['AGENTS.md', '.claude/skills/risk-review/SKILL.md', 'linkedin_jobs_scraper/notes.md']
)
def test_config_markdown_outside_docs_counts_towards_the_size(path: str) -> None:
    changed = [file_entry('linkedin_jobs_scraper/a.py', 1), file_entry(path, 1000)]
    assert decide(facts(changed=changed, approval_fp='fp-a')).tier == 'high'


def test_the_fingerprint_command_fails_when_git_cannot_compute_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'out'))
    assert main(['fingerprint', '--base', 'no-such-ref-207']) != 0
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('lines, tier', [(1000, 'low'), (1001, 'high')], ids=['1000', '1001'])
def test_more_than_1000_counted_lines_is_high_risk(lines: int, tier: str) -> None:
    changed = [
        file_entry('linkedin_jobs_scraper/a.py', lines - 1),
        file_entry('examples/run.py', 1),
        file_entry('tests/unit/test_a.py', 5000),
        file_entry('uv.lock', 5000),
        file_entry('CHANGELOG.md', 5000),
        file_entry('README.md', 5000),
        file_entry('docs/adr/0002-x.md', 5000),
    ]
    assert decide(facts(changed=changed, approval_fp='fp-a')).tier == tier


# Versions


@pytest.mark.parametrize(
    'bump, version',
    [('major', '11.0.0'), ('minor', '10.1.0'), ('patch', '10.0.3'), ('none', '10.0.2')],
)
def test_the_version_must_be_master_raised_by_the_judged_bump(bump: Bump, version: str) -> None:
    assert version_problem('10.0.2', version, bump) is None
    assert decide(facts(verdict=Verdict('low', bump, 'r'), version=version)).passed


def test_a_bump_taken_by_another_pr_meanwhile_is_stale() -> None:
    # The PR bumped 10.0.2 to 10.0.3, then another PR released 10.0.3 on master.
    decision = decide(facts(master='10.0.3', version='10.0.3'))
    assert not decision.passed
    assert decision.problems == (
        'version is 10.0.3, expected 10.0.4 (patch bump on master 10.0.3)',
    )


def test_a_bump_on_a_none_pr_is_a_mismatch() -> None:
    decision = decide(facts(verdict=Verdict('low', 'none', 'docs only')))
    assert decision.problems == ('version is 10.0.3, expected 10.0.2 (none bump on master 10.0.2)',)


def test_the_version_is_read_from_the_project_table() -> None:
    pyproject = '[tool.x]\nversion = "0"\n\n[project]\nname = "p"\nversion = "10.0.3"\n'
    assert read_version(pyproject) == '10.0.3'
    assert read_version(Path('pyproject.toml').read_text()) is not None


# Approvals


def test_an_approval_holds_after_a_master_merge_that_leaves_the_fingerprint_unchanged() -> None:
    reviews = [review('spinlud', 'APPROVED', 'sha-approved', '2026-12-07T11:20:04Z')]
    assert approval_commit(reviews) == 'sha-approved'
    # The adapter fingerprints sha-approved; merging master into the branch keeps it equal.
    decision = decide(facts(verdict=HIGH_MAJOR, version='11.0.0', review_blocking=(),
                            approval_fp='fp-a', fp='fp-a'))  # fmt: skip
    assert decision.passed


def test_an_approval_is_stale_after_a_new_push_changes_the_fingerprint() -> None:
    decision = decide(facts(verdict=HIGH_MAJOR, version='11.0.0', review_blocking=(),
                            approval_fp='fp-a', fp='fp-b'))  # fmt: skip
    assert decision.problems == ('high risk: the maintainer approved different changes',)


def test_a_high_risk_pr_with_no_approval_fails() -> None:
    decision = decide(facts(verdict=HIGH_MAJOR, version='11.0.0', review_blocking=()))
    assert decision.problems == ('high risk: waiting for the maintainer to approve these changes',)


def test_a_low_risk_pr_needs_no_approval() -> None:
    assert decide(facts()).passed


@pytest.mark.parametrize(
    'reviews, commit',
    [
        ([], None),
        (load('pr-205-reviews.json'), None),
        ([review('spinlud-bot', 'APPROVED', 'x', '2026-12-07T11:20:04Z')], None),
        (
            [
                review('spinlud', 'APPROVED', 'a', '2026-12-07T11:00:00Z'),
                review('spinlud', 'COMMENTED', 'b', '2026-12-07T12:00:00Z'),
            ],
            'a',
        ),
        (
            [
                review('spinlud', 'APPROVED', 'a', '2026-12-07T11:00:00Z'),
                review('spinlud', 'CHANGES_REQUESTED', 'b', '2026-12-07T12:00:00Z'),
            ],
            None,
        ),
        ([review('spinlud', 'DISMISSED', 'a', '2026-12-07T11:00:00Z')], None),
    ],
    ids=['none', 'coderabbit-comments', 'bot', 'comment-after', 'changes-after', 'dismissed'],
)
def test_only_the_maintainers_latest_decisive_review_can_approve(
    reviews: object, commit: str | None
) -> None:
    assert approval_commit(reviews) == commit


# The high-risk review


def test_blocking_findings_of_the_high_risk_review_fail_the_check() -> None:
    decision = decide(facts(verdict=HIGH_MAJOR, version='11.0.0', review_blocking=('leaks a token',),
                            approval_fp='fp-a'))  # fmt: skip
    assert decision.problems == ('review: leaks a token',)


def test_a_high_risk_review_that_gave_no_result_fails() -> None:
    decision = decide(facts(verdict=HIGH_MAJOR, version='11.0.0', approval_fp='fp-a'))
    assert decision.problems == ('the high-risk review gave no result',)


def test_blocking_findings_of_the_judge_fail_the_check() -> None:
    verdict = Verdict('low', 'patch', 'fix', ('LinkedIn-facing change without a Live check',))
    assert decide(facts(verdict=verdict)).problems == (
        'judge: LinkedIn-facing change without a Live check',
    )


# Fail closed


@pytest.mark.parametrize(
    'output',
    [None, '', '{}', '{"tier": "medium", "bump": "patch", "reason": "r", "blocking_findings": []}',
     '{"tier": "low", "bump": "patch", "reason": "r"}', 'not json'],
    ids=['skipped', 'empty', 'no-fields', 'bad-tier', 'no-findings', 'not-json'],
)  # fmt: skip
def test_a_missing_or_malformed_judge_result_fails(output: str | None) -> None:
    verdict = parse_verdict(output)
    assert verdict is None
    decision = decide(facts(verdict=verdict))
    assert not decision.passed
    assert decision.problems == ('the judge gave no verdict',)


def test_the_judges_structured_output_is_read() -> None:
    output = '{"tier": "low", "bump": "patch", "reason": "fix", "blocking_findings": []}'
    assert parse_verdict(output) == Verdict('low', 'patch', 'fix')


# Reuse


def record_comment(body: str, login: str = 'github-actions[bot]') -> dict[str, object]:
    return {'id': 7, 'user': {'login': login}, 'body': body}


RECORD_BODY = (
    '<!-- risk-review {"fingerprint": "fp-a", "head_sha": "sha-1", "verdict": {"tier": "high", '
    '"bump": "major", "reason": "r", "blocking_findings": []}, "reviewed": true, '
    '"review_blocking": []} -->\n### Review: passed'
)


def test_model_results_are_reused_while_only_master_moved() -> None:
    record = parse_record([record_comment(RECORD_BODY)])
    planned = plan(pull(205), files(205), record, 'fp-a')
    assert planned.reuse == record
    assert not planned.run_judge


def test_a_real_change_reruns_the_models_on_the_changes_since_the_last_review() -> None:
    planned = plan(pull(205), files(205), parse_record([record_comment(RECORD_BODY)]), 'fp-b')
    assert planned.reuse is None
    assert planned.run_judge
    assert planned.since_sha == 'sha-1'


def test_a_record_posted_by_anyone_but_the_workflow_is_ignored() -> None:
    assert parse_record([record_comment(RECORD_BODY, login='spinlud-bot')]) is None


def test_the_first_run_reviews_the_whole_pr_and_a_large_pr_is_reviewed_even_if_judged_low() -> None:
    planned = plan(pull(196), files(196), None, 'fp-a')
    assert planned.run_judge
    assert planned.run_reviewer_if_low
    assert planned.since_sha is None


def test_an_unknown_fingerprint_reuses_nothing() -> None:
    record = Record('fp-a', 'sha-1', LOW_PATCH)
    assert plan(pull(205), files(205), record, None).reuse is None


def test_a_high_risk_record_without_a_review_is_not_reused() -> None:
    record = Record('fp-a', 'sha-1', HIGH_MAJOR, reviewed=False)
    planned = plan(pull(205), files(205), record, 'fp-a')
    assert planned.reuse is None
    assert planned.run_judge


# Release


@pytest.mark.parametrize(
    ('version', 'tags', 'expected'),
    [
        ('10.0.4', ['v10.0.2', 'v10.0.3', 'v9.9.9'], 'v10.0.4'),
        ('10.0.3', ['v10.0.2', 'v10.0.3', 'v9.9.9'], None),
        ('10.0.3', ['v9.10.0', 'v10.0.3', 'v10.0.10-rc1'], None),
        ('10.0.10', ['v10.0.9', 'v10.0.3'], 'v10.0.10'),
        ('1.0.0', [], 'v1.0.0'),
        ('10.0.2', ['v10.0.2', 'v10.0.3'], None),
        ('10.0.1', ['v10.0.2', 'v10.0.3'], None),
    ],
    ids=[
        'next',
        'latest',
        'other-shapes',
        'numeric-order',
        'first',
        'reverted-bump',
        'untagged-older',
    ],
)
def test_release_tag_only_when_the_version_is_above_every_tag(
    version: str, tags: list[str], expected: str | None
) -> None:
    assert release_tag(version, tags) == expected
