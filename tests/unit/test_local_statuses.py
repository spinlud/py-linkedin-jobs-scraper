"""Tests for the gate's decisions behind the statuses posted from the maintainer's machine:
`review/peer` (`npm run review`) and `e2e/live` (`npm run test:e2e:live`).

`agy-output.json` is a real `agy -p --output-format json --json-schema` peer review and `e2e-statuses.json` a real
`e2e/live` status posted by the wrapper; other inputs change only some of their fields. Fingerprints are opaque strings: the gate only compares them.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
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
    parse_peer_records,
    parse_peer_review,
    peer_plan,
    peer_status,
    render_peer_comment,
)

FIXTURES = Path(__file__).parent / 'fixtures' / 'risk_review'


def peer_output(structured: object, **envelope: object) -> str:
    captured = json.loads((FIXTURES / 'agy-output.json').read_text())
    return json.dumps({**captured, 'structured_output': structured, **envelope})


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
    reasons=('a.py:3: bug',),
)


# The reviewer's output


def test_the_real_agy_output_without_findings_is_a_clean_review() -> None:
    assert parse_peer_review((FIXTURES / 'agy-output.json').read_text()) == ((), ())


def test_findings_are_read_from_the_structured_output() -> None:
    out = peer_output({'blocking_findings': ['a.py:3: bug'], 'suggestions': ['b.py:1: name']})
    assert parse_peer_review(out) == (('a.py:3: bug',), ('b.py:1: name',))


@pytest.mark.parametrize(
    'envelope',
    [
        {'status': 'ERROR', 'error': 'quota exhausted'},
        {'status': 'TIMEOUT'},
        {'status': None},
        {'status': 'success'},
    ],
    ids=['error', 'timeout', 'no-status', 'another-status'],
)
def test_a_failed_agy_run_is_no_review(envelope: dict[str, object]) -> None:
    assert parse_peer_review(peer_output({'blocking_findings': []}, **envelope)) is None


@pytest.mark.parametrize(
    'structured', [None, {}, {'blocking_findings': 'a.py:3: bug'}, {'blocking_findings': [3]}]
)
def test_a_missing_or_malformed_structured_output_is_no_review(structured: object) -> None:
    assert parse_peer_review(peer_output(structured)) is None
    assert parse_peer_review('') is None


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
    records = parse_peer_records(comments)
    assert records == [FIRST, second]
    assert records[-1].url is not None
    assert records[-1].url.endswith('-3')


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
        'reasons': ['a.py:3: bug'],
    }


def test_legacy_neon_review_record_is_still_parsed() -> None:
    legacy = (
        '<!-- neon-review {"fingerprint": "fp-legacy", "head_sha": "sha-0", "round": 2, '
        '"blocking": ["x.py:1: old"]} -->\n### Neon review, round 2\n'
    )
    records = parse_peer_records([comment(legacy, number=4)])
    assert records == [PeerRecord('fp-legacy', 'sha-0', 2, ('x.py:1: old',))]


def test_a_record_posted_by_someone_else_is_ignored() -> None:
    assert parse_peer_records([posted(FIRST, login='someone')]) == []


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
    out, peer, comment_out = tmp_path / 'out', tmp_path / 'peer.json', tmp_path / 'comment.md'
    peer.write_text(peer_output({'blocking_findings': [], 'suggestions': ['d.py:7: tighten type']}))
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    argv = [
        'peer-result',
        '--peer-output',
        str(peer),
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
    records = parse_peer_records([comment(comment_out.read_text(), number=1)])
    assert records == [
        PeerRecord(
            'fp-a',
            'sha-2',
            2,
            (),
            suggestions=('d.py:7: tighten type',),
            model='gemini-4-neon-high',
            provider='agy',
            timestamp='2026-12-08T11:00:00Z',
            reasons=('no blocking findings',),
        )
    ]


def test_peer_result_records_blocking_and_escalation_reasons_on_round_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, peer, comment_out = tmp_path / 'out', tmp_path / 'peer.json', tmp_path / 'comment.md'
    peer.write_text(peer_output({'blocking_findings': ['a.py:3: bug'], 'suggestions': []}))
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    argv = [
        'peer-result',
        '--peer-output',
        str(peer),
        '--fingerprint',
        'fp-a',
        '--round',
        str(ROUND_CAP),
        '--head',
        'sha-5',
        '--comment-out',
        str(comment_out),
        '--model',
        'gemini-4-neon-high',
        '--provider',
        'agy',
        '--timestamp',
        '2026-12-08T11:30:00Z',
    ]
    assert main(argv) == 0
    assert outputs(out)['escalate'] == 'true'
    records = parse_peer_records([comment(comment_out.read_text(), number=1)])
    assert len(records) == 1
    assert records[0].reasons == (
        'a.py:3: bug',
        f'escalated to @spinlud after {ROUND_CAP} rounds',
    )


def test_peer_result_records_gemini_neon_through_agy_when_no_model_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    peer, comment_out = tmp_path / 'peer.json', tmp_path / 'comment.md'
    peer.write_text(peer_output({'blocking_findings': [], 'suggestions': []}))
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'out'))
    argv = ['peer-result', '--peer-output', str(peer), '--fingerprint', 'fp-a', '--round', '1']
    assert main([*argv, '--head', 'sha-1', '--comment-out', str(comment_out)]) == 0
    records = parse_peer_records([comment(comment_out.read_text(), number=1)])
    assert [(record.model, record.provider) for record in records] == [
        ('gemini-4-neon-high', 'agy')
    ]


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
    records = parse_peer_records([posted(capped)])
    assert len(records) == 1
    record = records[0]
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
def test_no_peer_output_is_an_error_not_a_review(
    content: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, peer = tmp_path / 'out', tmp_path / 'peer.json'
    if content is not None:
        peer.write_text(content)
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    argv = ['peer-result', '--peer-output', str(peer), '--fingerprint', 'fp-a', '--round', '1']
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


def _git_env() -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    return {
        **base,
        'GIT_AUTHOR_NAME': 'test',
        'GIT_AUTHOR_EMAIL': 'test@example.com',
        'GIT_COMMITTER_NAME': 'test',
        'GIT_COMMITTER_EMAIL': 'test@example.com',
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_CONFIG_NOSYSTEM': '1',
    }


def _git_in(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['git', *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
    ).stdout


def test_e2e_wrapper_requires_live_run_when_renaming_non_allowlisted_file_into_allowlist(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    skill_dir = repo_root / '.claude' / 'skills' / 'risk-review'

    origin = tmp_path / 'origin.git'
    origin.mkdir()
    _git_in(origin, 'init', '--bare', '-b', 'master')

    repo = tmp_path / 'repo'
    repo.mkdir()
    _git_in(repo, 'init', '-b', 'master')
    _git_in(repo, 'remote', 'add', 'origin', str(origin))

    base_skill = repo / '.claude' / 'skills' / 'risk-review'
    base_skill.mkdir(parents=True)
    (base_skill / 'risk_gate.py').write_text((skill_dir / 'risk_gate.py').read_text())
    (base_skill / 'SKILL.md').write_text('# Risk review\n')
    live_test = repo / 'tests' / 'test_cli.py'
    live_test.parent.mkdir(parents=True)
    live_test.write_text('def test_live_cli() -> None:\n    assert True\n')
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'base')
    _git_in(repo, 'push', '-u', 'origin', 'master')

    _git_in(repo, 'checkout', '-b', 'pr')
    (repo / 'tests' / 'manual').mkdir(parents=True)
    _git_in(repo, 'mv', 'tests/test_cli.py', 'tests/manual/test_cli.py')
    _git_in(repo, 'commit', '-m', 'move live test into allowlisted directory')
    head_sha = _git_in(repo, 'rev-parse', 'HEAD').strip()

    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    (fake_bin / 'python3').symlink_to(Path(sys.executable))

    status_log = tmp_path / 'status.log'
    npm_log = tmp_path / 'npm.log'

    gh_stub = fake_bin / 'gh'
    gh_stub.write_text(
        '#!/usr/bin/env bash\n'
        'set -euo pipefail\n'
        'if [ "$1" = pr ] && [ "$2" = view ]; then\n'
        f'  printf "master %s\\n" "{head_sha}"\n'
        '  exit 0\n'
        'fi\n'
        'case "$*" in\n'
        '  *"/pulls/"*"/commits"*)\n'
        f'    printf "%s\\n" "{head_sha}"\n'
        '    ;;\n'
        '  *"/commits/"*"/statuses"*)\n'
        '    printf "[]\\n"\n'
        '    ;;\n'
        '  *"/statuses/"*)\n'
        f'    printf "%s\\n" "$*" >> "{status_log}"\n'
        '    ;;\n'
        '  *)\n'
        '    printf "unexpected gh call: %s\\n" "$*" >&2\n'
        '    exit 1\n'
        '    ;;\n'
        'esac\n'
    )
    gh_stub.chmod(0o755)

    npm_stub = fake_bin / 'npm'
    npm_stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{npm_log}"\nexit 1\n')
    npm_stub.chmod(0o755)

    env = _git_env()
    env.pop('LI_E2E_LOCK_FILE', None)
    env['PATH'] = f'{fake_bin}:{env.get("PATH", "")}'
    env['LI_CHROME_USER_DATA_DIR'] = str(tmp_path / 'chrome-profile')

    result = subprocess.run(
        ['bash', str(skill_dir / 'e2e.sh'), '1'],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert npm_log.is_file()
    assert 'test:e2e' in npm_log.read_text()
    assert not status_log.exists()


# Finding the PR of the current branch


def _wrapper_run(tmp_path: Path, *, detached: bool) -> tuple[subprocess.CompletedProcess[str], str]:
    """Runs `e2e.sh` with no PR number on branch `feature` (or a detached HEAD) against a `gh`
    stub that answers `pr list` with PR 7 and logs every call; returns the run and the log."""
    skill_dir = Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'risk-review'
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git_in(repo, 'init', '-b', 'master')
    (repo / 'README.md').write_text('x\n')
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'base')
    _git_in(repo, 'checkout', '-b', 'feature')
    if detached:
        _git_in(repo, 'checkout', '--detach')

    gh_log = tmp_path / 'gh.log'
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    gh_stub = fake_bin / 'gh'
    gh_stub.write_text(
        '#!/usr/bin/env bash\n'
        f'printf "%s\\n" "$*" >> "{gh_log}"\n'
        'if [ "$1 $2" = "pr list" ]; then echo 7; exit 0; fi\n'
        'exit 1\n'
    )
    gh_stub.chmod(0o755)
    env = _git_env()
    env['PATH'] = f'{fake_bin}:{env.get("PATH", "")}'
    result = subprocess.run(
        ['bash', str(skill_dir / 'e2e.sh')],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result, gh_log.read_text() if gh_log.is_file() else ''


def test_the_wrapper_finds_the_pr_of_the_current_branch(tmp_path: Path) -> None:
    _, calls = _wrapper_run(tmp_path, detached=False)
    lookup, after = calls.splitlines()[:2]
    assert lookup.startswith('pr list --repo spinlud/py-linkedin-jobs-scraper --head feature ')
    assert after.startswith('pr view 7 ')


def test_a_detached_head_needs_the_pr_number(tmp_path: Path) -> None:
    result, calls = _wrapper_run(tmp_path, detached=True)
    assert result.returncode != 0
    assert 'detached HEAD: pass the PR number' in result.stderr
    assert calls == ''


# Queueing live runs that share a profile (`LI_E2E_LOCK_FILE`)

needs_flock = pytest.mark.skipif(shutil.which('flock') is None, reason='flock(1) is Linux-only')


def _live_run(tmp_path: Path, extra_env: dict[str, str]) -> tuple[subprocess.Popen[str], Path]:
    """Starts `e2e.sh 1` on a PR that changes runtime code, so a live run is required, with a `gh`
    stub that reports no earlier pass and an `npm` stub that logs its arguments and whether
    `LI_E2E_LOCK_FILE` was held while it ran; returns the process and the npm log."""
    skill_dir = Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'risk-review'
    origin = tmp_path / 'origin.git'
    origin.mkdir()
    _git_in(origin, 'init', '--bare', '-b', 'master')
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git_in(repo, 'init', '-b', 'master')
    _git_in(repo, 'remote', 'add', 'origin', str(origin))
    base_skill = repo / '.claude' / 'skills' / 'risk-review'
    base_skill.mkdir(parents=True)
    (base_skill / 'risk_gate.py').write_text((skill_dir / 'risk_gate.py').read_text())
    (base_skill / 'SKILL.md').write_text('# Risk review\n')
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'base')
    _git_in(repo, 'push', '-u', 'origin', 'master')
    _git_in(repo, 'checkout', '-b', 'pr')
    (repo / 'linkedin_jobs_scraper').mkdir()
    (repo / 'linkedin_jobs_scraper' / 'scraper.py').write_text('x = 1\n')
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'runtime change')
    head_sha = _git_in(repo, 'rev-parse', 'HEAD').strip()

    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    (fake_bin / 'python3').symlink_to(Path(sys.executable))
    gh_stub = fake_bin / 'gh'
    gh_stub.write_text(
        '#!/usr/bin/env bash\n'
        'if [ "$1" = pr ] && [ "$2" = view ]; then\n'
        f'  printf "master %s\\n" "{head_sha}"; exit 0\n'
        'fi\n'
        'case "$*" in\n'
        f'  *"/pulls/"*"/commits"*) printf "%s\\n" "{head_sha}" ;;\n'
        '  *"/commits/"*"/statuses"*) printf "[]\\n" ;;\n'
        '  *) exit 1 ;;\n'
        'esac\n'
    )
    gh_stub.chmod(0o755)
    npm_log = tmp_path / 'npm.log'
    npm_stub = fake_bin / 'npm'
    npm_stub.write_text(
        '#!/usr/bin/env bash\n'
        f'printf "%s\\n" "$*" >> "{npm_log}"\n'
        'if [ -n "${LI_E2E_LOCK_FILE:-}" ] && ! flock -n "$LI_E2E_LOCK_FILE" true; then\n'
        f'  echo "lock held" >> "{npm_log}"\n'
        'fi\n'
        'exit 1\n'
    )
    npm_stub.chmod(0o755)

    env = _git_env()
    env.pop('LI_E2E_LOCK_FILE', None)
    env['PATH'] = f'{fake_bin}:{env.get("PATH", "")}'
    env['LI_CHROME_USER_DATA_DIR'] = str(tmp_path / 'chrome-profile')
    env.update(extra_env)
    process = subprocess.Popen(
        ['bash', str(skill_dir / 'e2e.sh'), '1'],
        cwd=repo,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    return process, npm_log


def _locked_profile(tmp_path: Path, owner: str) -> Path:
    """A profile whose `SingletonLock` points at `owner` (`<hostname>-<pid>`), as Chrome leaves it."""
    profile = tmp_path / 'chrome-profile'
    profile.mkdir()
    (profile / 'SingletonLock').symlink_to(owner)
    (profile / 'SingletonCookie').symlink_to('5678')
    return profile


def _dead_pid() -> int:
    finished = subprocess.Popen(['true'])
    finished.wait()
    return finished.pid


E2E_LOCK = 'e2e.lock'


def test_without_the_e2e_lock_a_leftover_profile_lock_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A lock file inherited from the caller's environment must not reach the unlocked run.
    monkeypatch.setenv('LI_E2E_LOCK_FILE', str(tmp_path / 'inherited.lock'))
    profile = _locked_profile(tmp_path, f'{socket.gethostname()}-{_dead_pid()}')
    process, npm_log = _live_run(tmp_path, {})
    _, stderr = process.communicate(timeout=60)
    assert process.returncode != 0
    assert f'another Chrome is using {profile}' in stderr
    assert not npm_log.exists()


@needs_flock
def test_under_the_e2e_lock_a_profile_lock_of_a_dead_chrome_here_is_cleared_and_the_suite_runs_locked(
    tmp_path: Path,
) -> None:
    profile = _locked_profile(tmp_path, f'{socket.gethostname()}-{_dead_pid()}')
    process, npm_log = _live_run(tmp_path, {'LI_E2E_LOCK_FILE': str(tmp_path / E2E_LOCK)})
    process.communicate(timeout=60)
    assert not (profile / 'SingletonLock').is_symlink()
    assert not (profile / 'SingletonCookie').is_symlink()
    assert npm_log.read_text().splitlines()[1:] == ['lock held']
    assert npm_log.read_text().startswith('run test:e2e ')


@needs_flock
def test_under_the_e2e_lock_a_profile_lock_of_a_live_chrome_here_stops_the_run(
    tmp_path: Path,
) -> None:
    profile = _locked_profile(tmp_path, f'{socket.gethostname()}-{os.getpid()}')
    process, npm_log = _live_run(tmp_path, {'LI_E2E_LOCK_FILE': str(tmp_path / E2E_LOCK)})
    _, stderr = process.communicate(timeout=60)
    assert process.returncode != 0
    assert f'Chrome {os.getpid()} is using {profile}' in stderr
    assert (profile / 'SingletonLock').is_symlink()
    assert not npm_log.exists()


@needs_flock
def test_under_the_e2e_lock_a_profile_lock_from_another_sandbox_is_waited_for(
    tmp_path: Path,
) -> None:
    profile = _locked_profile(tmp_path, 'other-sandbox-1234')
    process, npm_log = _live_run(tmp_path, {'LI_E2E_LOCK_FILE': str(tmp_path / E2E_LOCK)})
    assert process.stdout is not None
    assert process.stdout.readline().startswith('Waiting for the Chrome of other-sandbox-1234')
    assert not npm_log.exists()
    (profile / 'SingletonLock').unlink()
    process.communicate(timeout=60)
    assert npm_log.read_text().startswith('run test:e2e ')


@needs_flock
def test_a_live_run_waits_for_the_one_holding_the_e2e_lock(tmp_path: Path) -> None:
    lock_file = tmp_path / E2E_LOCK
    with lock_file.open('a') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        process, npm_log = _live_run(tmp_path, {'LI_E2E_LOCK_FILE': str(lock_file)})
        assert process.stdout is not None
        assert process.stdout.readline().startswith(f'Waiting for the live run holding {lock_file}')
        assert not npm_log.exists()
    process.communicate(timeout=60)
    assert npm_log.read_text().startswith('run test:e2e ')
