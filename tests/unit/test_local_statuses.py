"""Tests for the gate's decisions behind the statuses posted from the maintainer's machine:
`review/peer` (`npm run review`) and `e2e/live` (`npm run test:e2e:live`).

`agy-output.json` is a real `agy -p --output-format json` result and `e2e-statuses.json` a real
`e2e/live` status posted by the wrapper; other inputs change only some of their fields. Fingerprints are opaque strings: the gate only compares them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from risk_gate import (
    PEER_MARKER,
    ROUND_CAP,
    PeerRecord,
    e2e_passed,
    e2e_required,
    find_e2e_pass,
    main,
    parse_agy_review,
    parse_peer_record,
    peer_plan,
    peer_status,
    render_peer_comment,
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


def posted(record: PeerRecord, login: str = 'spinlud-bot', number: int = 1) -> dict[str, object]:
    return comment(render_peer_comment(record), login, number)


FIRST = PeerRecord(
    'fp-a',
    'sha-1',
    1,
    ('a.py:3: bug',),
    suggestions=('b.py:1: rename',),
    model='gemini-4-neon-high',
    provider='agy',
    timestamp='2026-12-08T10:00:00Z',
)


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
    second = PeerRecord(
        'fp-b',
        'sha-2',
        2,
        (),
        suggestions=('c.py:2: simplify',),
        model='gemini-4-neon-high',
        provider='agy',
        timestamp='2026-12-08T10:15:00Z',
    )
    comments = [posted(FIRST, number=1), comment('lgtm', number=2), posted(second, number=3)]
    record = parse_peer_record(comments)
    assert record == second
    assert record is not None
    assert record.url is not None
    assert record.url.endswith('-3')


def test_peer_comment_writes_peer_marker_and_audit_metadata() -> None:
    rendered = render_peer_comment(FIRST)
    assert rendered.startswith(PEER_MARKER)
    payload = json.loads(rendered[len(PEER_MARKER) :].split(' -->', 1)[0])
    assert payload == {
        'fingerprint': 'fp-a',
        'head_sha': 'sha-1',
        'round': 1,
        'blocking': ['a.py:3: bug'],
        'suggestions': ['b.py:1: rename'],
        'model': 'gemini-4-neon-high',
        'provider': 'agy',
        'timestamp': '2026-12-08T10:00:00Z',
    }


def test_legacy_neon_review_record_is_still_parsed() -> None:
    legacy = (
        '<!-- neon-review {"fingerprint": "fp-legacy", "head_sha": "sha-0", "round": 2, '
        '"blocking": ["x.py:1: old"]} -->\n### Neon review, round 2\n'
    )
    record = parse_peer_record([comment(legacy, number=4)])
    assert record == PeerRecord('fp-legacy', 'sha-0', 2, ('x.py:1: old',))


def test_a_record_posted_by_someone_else_is_ignored() -> None:
    assert parse_peer_record([posted(FIRST, login='someone')]) is None


# Plan: reuse, rounds and incremental review


def test_the_first_review_is_round_one_of_the_whole_pr() -> None:
    planned = peer_plan(None, 'fp-a')
    assert (planned.reuse, planned.round, planned.since_sha) == (None, 1, None)


def test_an_unchanged_fingerprint_reuses_the_review_without_the_model() -> None:
    assert peer_plan(FIRST, 'fp-a').reuse == FIRST


def test_new_changes_review_only_what_came_after_the_last_reviewed_commit() -> None:
    planned = peer_plan(FIRST, 'fp-b')
    assert (planned.reuse, planned.round, planned.since_sha) == (None, 2, 'sha-1')


def test_no_fingerprint_never_reuses() -> None:
    assert peer_plan(FIRST, None).reuse is None


def test_peer_plan_forwards_prior_suggestions_across_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = PeerRecord(
        'fp-b',
        'sha-2',
        2,
        ('a.py:9: still broken',),
        suggestions=('b.py:1: rename', 'c.py:4: extract helper'),
        model='gemini-4-neon-high',
        provider='agy',
        timestamp='2026-12-08T10:15:00Z',
    )
    comments_file = tmp_path / 'comments.json'
    comments_file.write_text(json.dumps([posted(FIRST, number=1), posted(second, number=2)]))
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))

    assert main(['peer-plan', '--comments', str(comments_file), '--fingerprint', 'fp-c']) == 0
    values = outputs(out)
    assert values['round'] == '3'
    assert json.loads(values['previous']) == ['a.py:9: still broken']
    assert json.loads(values['previous_suggestions']) == [
        'b.py:1: rename',
        'c.py:4: extract helper',
    ]


def test_peer_result_writes_suggestions_and_audit_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, agy, comment_out = tmp_path / 'out', tmp_path / 'agy.json', tmp_path / 'comment.md'
    agy.write_text(agy_output({'blocking_findings': [], 'suggestions': ['d.py:7: tighten type']}))
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    argv = [
        'peer-result',
        '--agy-output',
        str(agy),
        '--fingerprint',
        'fp-a',
        '--round',
        '2',
        '--head',
        'sha-2',
        '--comment-out',
        str(comment_out),
        '--model',
        'gemini-4-neon-high',
        '--provider',
        'agy',
        '--timestamp',
        '2026-12-08T11:00:00Z',
    ]
    assert main(argv) == 0
    assert outputs(out)['state'] == 'success'
    record = parse_peer_record([comment(comment_out.read_text(), number=1)])
    assert record == PeerRecord(
        'fp-a',
        'sha-2',
        2,
        (),
        suggestions=('d.py:7: tighten type',),
        model='gemini-4-neon-high',
        provider='agy',
        timestamp='2026-12-08T11:00:00Z',
    )


# The status


def test_no_blocking_findings_is_green() -> None:
    status = peer_status('fp-a', 1, ())
    assert (status.state, status.escalate) == ('success', False)
    assert 'fp=fp-a' in status.description


def test_blocking_findings_are_red() -> None:
    status = peer_status('fp-a', 2, ('x', 'y'))
    assert status.state == 'failure'
    assert '2 blocking' in status.description


def test_blocking_findings_after_the_fifth_round_go_to_the_maintainer() -> None:
    assert ROUND_CAP == 5
    assert not peer_status('fp-a', 4, ('x',)).escalate
    capped = peer_status('fp-a', 5, ('x',))
    assert (capped.state, capped.escalate) == ('failure', True)
    assert 'maintainer' in capped.description
    assert not peer_status('fp-a', 5, ()).escalate


def test_a_reused_capped_record_still_goes_to_the_maintainer() -> None:
    capped = PeerRecord('fp-a', 'sha-5', 5, ('x',))
    record = parse_peer_record([posted(capped)])
    assert record is not None
    planned = peer_plan(record, 'fp-a')
    assert planned.reuse is not None
    assert peer_status(record.fingerprint, record.round, record.blocking).escalate


def test_the_description_fits_the_status_limit() -> None:
    assert len(peer_status('f' * 200, 9, ('x',)).description) <= 140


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
    review = {**status('success', 'x · fp=fp-a'), 'context': 'review/peer'}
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
    argv = ['peer-result', '--agy-output', str(agy), '--fingerprint', 'fp-a', '--round', '1']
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


@pytest.mark.parametrize(
    'paths',
    [
        ['README.md', 'CHANGELOG.md'],
        ['docs/adr/0002-risk-based-merge-and-release.md'],
        ['tests/unit/test_risk_gate.py', 'tests/browser/test_x.py', 'tests/manual/test_y.py'],
        ['examples/example.py'],
        ['.github/workflows/review.yml', '.claude/skills/risk-review/risk_gate.py'],
        ['.agents/skills/risk-review/SKILL.md', '.githooks/pre-commit'],
        ['AGENTS.md', 'CLAUDE.md', '.coderabbit.yaml'],
        [],
    ],
    ids=[
        'readme-changelog',
        'docs',
        'non-live-tests',
        'examples',
        'ci-and-claude',
        'agents-and-hooks',
        'agent-and-coderabbit-docs',
        'empty',
    ],
)
def test_the_live_suite_is_skipped_when_every_path_is_in_the_safe_allowlist(
    paths: list[str],
) -> None:
    assert e2e_required(paths) is False


@pytest.mark.parametrize(
    'paths',
    [
        ['linkedin_jobs_scraper/utils/browser.py'],
        ['README.md', 'linkedin_jobs_scraper/linkedin_scraper.py'],
        ['tests/test_cli.py'],
        ['tests/test_programmatic.py'],
        ['tests/shared.py'],
        ['pyproject.toml'],
        ['uv.lock'],
        ['package.json'],
        ['.python-version'],
        ['docs/../linkedin_jobs_scraper/login.py'],
        ['unknown-root-file.py'],
    ],
    ids=[
        'internal-runtime-refactor',
        'mixed-doc-and-runtime',
        'live-e2e-cli',
        'live-e2e-programmatic',
        'live-e2e-shared',
        'pyproject',
        'uv-lock',
        'package-json',
        'python-version',
        'path-traversal',
        'unknown-file',
    ],
)
def test_the_live_suite_is_required_for_runtime_packaging_and_live_e2e_paths(
    paths: list[str],
) -> None:
    assert e2e_required(paths) is True


def test_e2e_required_cli_reads_changed_files_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = tmp_path / 'changed.txt'
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))

    changed.write_text('README.md\ndocs/adr/0001.md\n')
    assert main(['e2e-required', '--changed-files', str(changed)]) == 0
    assert outputs(out)['required'] == 'false'

    out.unlink()
    changed.write_text('README.md\ntests/test_cli.py\n')
    assert main(['e2e-required', '--changed-files', str(changed)]) == 0
    assert outputs(out)['required'] == 'true'
