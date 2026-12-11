"""Tests for the gate's decisions behind the statuses posted from the maintainer's machine:
`review/neon` (`npm run review`) and `e2e/live` (`npm run test:e2e:live`).

`agy-output.json` is a real `agy -p --output-format json` result and `e2e-statuses.json` a real
`e2e/live` status posted by the wrapper; other inputs change only some of their fields. Fingerprints are opaque strings: the gate only compares them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from risk_gate import (
    ROUND_CAP,
    NeonRecord,
    e2e_passed,
    e2e_required,
    find_e2e_pass,
    main,
    neon_plan,
    neon_status,
    parse_agy_review,
    parse_neon_record,
    render_neon_comment,
)

FIXTURES = Path(__file__).parent / 'fixtures' / 'risk_review'


def agy_output(structured: object, status: str = 'SUCCESS') -> str:
    captured = json.loads((FIXTURES / 'agy-output.json').read_text())
    return json.dumps({**captured, 'status': status, 'structured_output': structured})


def comment(body: str, login: str = 'spinlud-bot', number: int = 1) -> dict[str, object]:
    return {
        'id': number,
        'user': {'login': login},
        'body': body,
        'html_url': f'https://github.com/spinlud/py-linkedin-jobs-scraper/pull/1#issuecomment-{number}',
    }


def posted(record: NeonRecord, login: str = 'spinlud-bot', number: int = 1) -> dict[str, object]:
    return comment(render_neon_comment(record, ()), login, number)


FIRST = NeonRecord('fp-a', 'sha-1', 1, ('a.py:3: bug',))


# The reviewer's output


def test_the_real_agy_output_without_findings_is_no_review() -> None:
    assert parse_agy_review((FIXTURES / 'agy-output.json').read_text()) is None


def test_findings_are_read_from_the_structured_output() -> None:
    out = agy_output({'blocking_findings': ['a.py:3: bug'], 'suggestions': ['b.py:1: name']})
    assert parse_agy_review(out) == (('a.py:3: bug',), ('b.py:1: name',))


def test_a_failed_agy_run_is_no_review() -> None:
    assert parse_agy_review(agy_output({'blocking_findings': []}, 'ERROR')) is None
    assert parse_agy_review('') is None


# The record of the last review, in the findings comment


def test_the_latest_record_of_the_bot_is_read_back() -> None:
    second = NeonRecord('fp-b', 'sha-2', 2, ())
    comments = [posted(FIRST, number=1), comment('lgtm', number=2), posted(second, number=3)]
    record = parse_neon_record(comments)
    assert record == second
    assert record is not None
    assert record.url is not None
    assert record.url.endswith('-3')


def test_a_record_posted_by_someone_else_is_ignored() -> None:
    assert parse_neon_record([posted(FIRST, login='someone')]) is None


# Plan: reuse, rounds and incremental review


def test_the_first_review_is_round_one_of_the_whole_pr() -> None:
    planned = neon_plan(None, 'fp-a')
    assert (planned.reuse, planned.round, planned.since_sha) == (None, 1, None)


def test_an_unchanged_fingerprint_reuses_the_review_without_the_model() -> None:
    assert neon_plan(FIRST, 'fp-a').reuse == FIRST


def test_new_changes_review_only_what_came_after_the_last_reviewed_commit() -> None:
    planned = neon_plan(FIRST, 'fp-b')
    assert (planned.reuse, planned.round, planned.since_sha) == (None, 2, 'sha-1')


def test_no_fingerprint_never_reuses() -> None:
    assert neon_plan(FIRST, None).reuse is None


# The status


def test_no_blocking_findings_is_green() -> None:
    status = neon_status('fp-a', 1, ())
    assert (status.state, status.escalate) == ('success', False)
    assert 'fp=fp-a' in status.description


def test_blocking_findings_are_red() -> None:
    status = neon_status('fp-a', 2, ('x', 'y'))
    assert status.state == 'failure'
    assert '2 blocking' in status.description


def test_blocking_findings_after_the_fifth_round_go_to_the_maintainer() -> None:
    assert ROUND_CAP == 5
    assert not neon_status('fp-a', 4, ('x',)).escalate
    capped = neon_status('fp-a', 5, ('x',))
    assert (capped.state, capped.escalate) == ('failure', True)
    assert 'maintainer' in capped.description
    assert not neon_status('fp-a', 5, ()).escalate


def test_a_reused_capped_record_still_goes_to_the_maintainer() -> None:
    capped = NeonRecord('fp-a', 'sha-5', 5, ('x',))
    record = parse_neon_record([posted(capped)])
    assert record is not None
    planned = neon_plan(record, 'fp-a')
    assert planned.reuse is not None
    assert neon_status(record.fingerprint, record.round, record.blocking).escalate


def test_the_description_fits_the_status_limit() -> None:
    assert len(neon_status('f' * 200, 9, ('x',)).description) <= 140


# The e2e wrapper

JUNIT = (
    '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" errors="{e}" '
    'failures="{f}" skipped="{s}" tests="{t}" time="1.0"></testsuite></testsuites>'
)


def test_a_live_run_passes_only_when_every_test_ran_and_passed() -> None:
    assert e2e_passed(JUNIT.format(e=0, f=0, s=0, t=6))
    assert not e2e_passed(JUNIT.format(e=0, f=1, s=0, t=6))
    assert not e2e_passed(JUNIT.format(e=1, f=0, s=0, t=6))


def test_a_run_that_skipped_for_lack_of_a_session_is_not_a_pass() -> None:
    assert not e2e_passed(JUNIT.format(e=0, f=0, s=6, t=6))
    assert not e2e_passed(JUNIT.format(e=0, f=0, s=0, t=0))
    assert not e2e_passed('')


def status(state: str, description: str, login: str = 'spinlud-bot') -> dict[str, object]:
    """A status in the shape of `e2e-statuses.json`, with another state, description and author."""
    captured = json.loads((FIXTURES / 'e2e-statuses.json').read_text())[0]
    return {**captured, 'state': state, 'description': description, 'creator': {'login': login}}


def test_the_captured_pass_is_reused_on_the_same_changes() -> None:
    captured = json.loads((FIXTURES / 'e2e-statuses.json').read_text())
    assert find_e2e_pass(captured, '9143f8bcfe5a') == 'live suite passed · fp=9143f8bcfe5a'


def test_an_earlier_pass_with_the_same_fingerprint_is_reused() -> None:
    statuses = [status('success', 'live suite passed · fp=fp-a')]
    assert find_e2e_pass(statuses, 'fp-a') == 'live suite passed · fp=fp-a'


def test_a_pass_on_other_changes_or_by_someone_else_is_not_reused() -> None:
    assert find_e2e_pass([status('success', 'live suite passed · fp=fp-b')], 'fp-a') is None
    assert find_e2e_pass([status('success', 'x · fp=fp-a', login='other')], 'fp-a') is None
    assert find_e2e_pass([status('success', 'x · fp=fp-a')], None) is None


def test_other_contexts_and_states_are_not_a_pass() -> None:
    review = {**status('success', 'x · fp=fp-a'), 'context': 'review/neon'}
    assert find_e2e_pass([review, status('failure', 'x · fp=fp-a')], 'fp-a') is None


# Statuses from missing or empty tool output


def outputs(path: Path) -> dict[str, str]:
    lines = path.read_text().splitlines()
    return dict(line.split('=', 1) for line in lines)


@pytest.mark.parametrize('content', [None, ''], ids=['missing', 'empty'])
def test_no_agy_output_is_an_error_not_a_review(
    content: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, agy = tmp_path / 'out', tmp_path / 'agy.json'
    if content is not None:
        agy.write_text(content)
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    argv = ['neon-result', '--agy-output', str(agy), '--fingerprint', 'fp-a', '--round', '1']
    assert main([*argv, '--head', 'sha-1', '--comment-out', str(tmp_path / 'c.md')]) == 0
    assert outputs(out)['state'] == 'error'


def test_a_live_run_without_a_report_did_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    assert main(['e2e-result', '--junit', str(tmp_path / 'none.xml'), '--fingerprint', 'fp-a']) == 0
    assert outputs(out)['passed'] == 'false'


# Whether a PR needs the live suite


def pyproject(version: str) -> str:
    return f'[project]\nname = "linkedin-jobs-scraper"\nversion = "{version}"\n'


@pytest.mark.parametrize(
    ('base', 'pr', 'required'),
    [('10.0.3', '10.0.3', False), ('10.0.3', '10.0.4', True), ('10.0.3', '11.0.0', True)],
    ids=['unchanged', 'patch', 'major'],
)
def test_the_live_suite_is_required_only_when_the_version_changed(
    base: str, pr: str, required: bool
) -> None:
    assert e2e_required(pyproject(base), pyproject(pr)) is required


def test_an_unreadable_version_requires_the_live_suite() -> None:
    assert e2e_required('[tool.x]\n', pyproject('10.0.3')) is True
