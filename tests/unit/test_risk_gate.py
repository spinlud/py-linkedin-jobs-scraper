"""Tests for the risk gate's decision functions, the seam between the `review` workflow and the
verdict of its check.

Every PR input is `gh api` JSON captured from this repo's PRs (`fixtures/risk_review/`, trimmed
to the fields the gate reads). No PR in the repo has an approval yet, so approvals are built from
the shape of a captured review. Fingerprints are opaque strings here: the gate only compares them.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from risk_gate import (
    FACTORY_APP,
    Bump,
    Facts,
    ManifestFiles,
    Pull,
    Record,
    Verdict,
    approval_commit,
    decide,
    fingerprint,
    forced_high_reasons,
    main,
    normalize_pyproject,
    normalize_uv_lock,
    parse_findings,
    parse_pull,
    parse_record,
    parse_verdict,
    plan,
    read_version,
    release_tag,
    render_record,
    version_problem,
)

FIXTURES = Path(__file__).parent / 'fixtures' / 'risk_review'


def load(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def pull(pr: int) -> Pull:
    return parse_pull(load(f'pr-{pr}-pull.json'))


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
    manifests: ManifestFiles | None = None,
) -> Facts:
    return Facts(
        pull=pull(pr),
        master_version=master,
        pr_version=version,
        verdict=verdict,
        review_blocking=review_blocking,
        approval_fingerprint=approval_fp,
        fingerprint=fp,
        manifests=manifests or ManifestFiles(),
    )


# Authors


@pytest.mark.parametrize(
    'pr, trusted',
    [(206, True), (99, False), (72, False)],
    ids=['maintainer', 'fork-sghiaseddin', 'fork-nibomed'],
)
def test_only_the_bot_and_the_maintainer_are_trusted(pr: int, trusted: bool) -> None:
    assert pull(pr).trusted is trusted


@pytest.mark.parametrize(
    'login, trusted',
    [('spinlud-bot', True), ('spinlud-factory[bot]', True), ('sghiaseddin', False)],
)
def test_a_same_repo_branch_is_trusted_only_for_the_bots_or_the_maintainer(
    login: str, trusted: bool
) -> None:
    captured = load('pr-206-pull.json')
    assert isinstance(captured, dict)
    assert parse_pull({**captured, 'user': {'login': login}}).trusted is trusted


def test_a_fork_pr_is_high_risk_with_no_model_run_and_waits_for_the_maintainer() -> None:
    planned = plan(pull(99), None, 'fp-a')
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


def test_a_large_pr_from_a_trusted_author_is_not_forced_high() -> None:
    # #196, by the maintainer, changes 1213 lines outside tests, lockfile, CHANGELOG and docs.
    assert decide(facts(196, approval_fp='fp-a')).tier == 'low'


# Manifest and lockfile deterministic high-risk guard

SAMPLE_PYPROJECT = (
    '[build-system]\n'
    'requires = ["hatchling"]\n\n'
    '[project]\n'
    'name = "linkedin-jobs-scraper"\n'
    'version = "10.0.2"\n'
    'dependencies = ["patchright>=1.64.4"]\n\n'
    '[tool.ruff.lint]\n'
    'ignore = ["SIM105"]\n\n'
    '[tool.mypy]\n'
    'strict = true\n'
)

SAMPLE_UV_LOCK = (
    'version = 1\n'
    'requires-python = ">=3.10"\n\n'
    '[[package]]\n'
    'name = "linkedin-jobs-scraper"\n'
    'version = "10.0.2"\n'
    'source = { editable = "." }\n'
    'dependencies = [\n'
    '    { name = "patchright" },\n'
    ']\n\n'
    '[[package]]\n'
    'name = "patchright"\n'
    'version = "1.64.4"\n'
)


def test_only_version_bump_in_pyproject_and_uv_lock_does_not_force_high() -> None:
    pr_py = SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"')
    pr_lock = SAMPLE_UV_LOCK.replace(
        'name = "linkedin-jobs-scraper"\nversion = "10.0.2"',
        'name = "linkedin-jobs-scraper"\nversion = "10.0.3"',
    )
    manifests = ManifestFiles(
        base_pyproject=SAMPLE_PYPROJECT,
        pr_pyproject=pr_py,
        base_lock=SAMPLE_UV_LOCK,
        pr_lock=pr_lock,
    )
    assert normalize_pyproject(SAMPLE_PYPROJECT) == normalize_pyproject(pr_py)
    assert normalize_uv_lock(SAMPLE_UV_LOCK) == normalize_uv_lock(pr_lock)
    assert forced_high_reasons(pull(205), manifests) == []
    decision = decide(facts(manifests=manifests))
    assert decision.tier == 'low'
    assert decision.passed


@pytest.mark.parametrize(
    'mutated',
    [
        SAMPLE_PYPROJECT.replace('patchright>=1.64.4', 'patchright>=1.65.0'),
        SAMPLE_PYPROJECT.replace('strict = true', 'strict = false'),
        SAMPLE_PYPROJECT.replace('ignore = ["SIM105"]', 'ignore = ["SIM105", "BLE001"]'),
        SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"  # extra'),
        SAMPLE_PYPROJECT.replace('version = "10.0.2"\n', ''),
    ],
    ids=['dependency', 'mypy-strict', 'ruff-ignore', 'version-comment', 'missing-version'],
)
def test_non_version_pyproject_edit_deterministically_forces_high(mutated: str) -> None:
    manifests = ManifestFiles(base_pyproject=SAMPLE_PYPROJECT, pr_pyproject=mutated)
    planned = plan(pull(205), None, 'fp-a', manifests=manifests)
    assert planned.forced_high
    assert planned.run_judge

    decision = decide(
        facts(
            verdict=LOW_PATCH,
            manifests=manifests,
            review_blocking=(),
        )
    )
    assert decision.tier == 'high'
    assert not decision.passed


@pytest.mark.parametrize(
    'mutated',
    [
        SAMPLE_UV_LOCK.replace('version = "1.64.4"', 'version = "1.65.0"'),
        SAMPLE_UV_LOCK.replace('version = 1', 'version = 2'),
        SAMPLE_UV_LOCK.replace('{ name = "patchright" }', '{ name = "other" }'),
        None,
    ],
    ids=['dep-version', 'lock-format-version', 'self-dependencies', 'deleted-lockfile'],
)
def test_non_version_uv_lock_edit_deterministically_forces_high(mutated: str | None) -> None:
    manifests = ManifestFiles(base_lock=SAMPLE_UV_LOCK, pr_lock=mutated)
    planned = plan(pull(205), None, 'fp-a', manifests=manifests)
    assert planned.forced_high
    assert planned.run_judge

    decision = decide(
        facts(
            verdict=LOW_PATCH,
            manifests=manifests,
            review_blocking=(),
        )
    )
    assert decision.tier == 'high'
    assert not decision.passed


def test_plan_cli_emits_forced_high_for_manifest_or_lock_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = tmp_path / 'comments.json'
    comments.write_text('[]')
    base_py = tmp_path / 'base.toml'
    pr_py = tmp_path / 'pr.toml'
    base_lock = tmp_path / 'base.lock'
    pr_lock = tmp_path / 'pr.lock'
    base_py.write_text(SAMPLE_PYPROJECT)
    pr_py.write_text(SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"'))
    base_lock.write_text(SAMPLE_UV_LOCK)
    pr_lock.write_text(SAMPLE_UV_LOCK.replace('version = "1.64.4"', 'version = "1.65.0"'))
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))

    rc = main(
        [
            'plan',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-a',
            '--base-pyproject',
            str(base_py),
            '--pr-pyproject',
            str(pr_py),
            '--base-lock',
            str(base_lock),
            '--pr-lock',
            str(pr_lock),
        ]
    )
    assert rc == 0
    values = dict(line.split('=', 1) for line in out.read_text().splitlines())
    assert values['forced_high'] == 'true'
    assert values['run_judge'] == 'true'


def test_plan_and_decide_cli_force_high_when_pr_deletes_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = tmp_path / 'comments.json'
    comments.write_text('[]')
    base_py = tmp_path / 'base.toml'
    pr_py = tmp_path / 'pr.toml'
    base_lock = tmp_path / 'base.lock'
    missing_pr_lock = tmp_path / 'deleted-uv.lock'
    base_py.write_text(SAMPLE_PYPROJECT)
    pr_py.write_text(SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"'))
    base_lock.write_text(SAMPLE_UV_LOCK)
    out = tmp_path / 'out'
    record_out = tmp_path / 'record.md'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    monkeypatch.setenv(
        'JUDGE',
        json.dumps({'tier': 'low', 'bump': 'patch', 'reason': 'fix', 'blocking_findings': []}),
    )
    monkeypatch.setenv('REVIEWER', json.dumps({'blocking_findings': []}))

    plan_rc = main(
        [
            'plan',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-a',
            '--base-pyproject',
            str(base_py),
            '--pr-pyproject',
            str(pr_py),
            '--base-lock',
            str(base_lock),
            '--pr-lock',
            str(missing_pr_lock),
        ]
    )
    assert plan_rc == 0
    plan_values = dict(line.split('=', 1) for line in out.read_text().splitlines())
    assert plan_values['forced_high'] == 'true'

    out.unlink()
    decide_rc = main(
        [
            'decide',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-a',
            '--master-pyproject',
            str(base_py),
            '--base-pyproject',
            str(base_py),
            '--pr-pyproject',
            str(pr_py),
            '--base-lock',
            str(base_lock),
            '--pr-lock',
            str(missing_pr_lock),
            '--record-out',
            str(record_out),
            '--judge-ran',
            '--reviewer-ran',
            '--model',
            'opus',
            '--provider',
            'anthropic',
        ]
    )
    assert decide_rc == 1
    assert '- **Tier:** high' in record_out.read_text()


def test_decide_cli_compares_manifest_against_merge_base_and_version_against_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = tmp_path / 'comments.json'
    comments.write_text('[]')
    base_py = tmp_path / 'base.toml'
    master_py = tmp_path / 'master.toml'
    pr_py = tmp_path / 'pr.toml'
    base_py.write_text(SAMPLE_PYPROJECT)
    # Master moved ahead with both a dependency bump and version 10.0.3 after merge-base.
    master_py.write_text(
        SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"').replace(
            'patchright>=1.64.4', 'patchright>=1.65.0'
        )
    )
    # PR only bumped version relative to its merge-base, to match master's next patch.
    pr_py.write_text(SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.4"'))
    out = tmp_path / 'out'
    record_out = tmp_path / 'record.md'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    monkeypatch.setenv(
        'JUDGE',
        json.dumps({'tier': 'low', 'bump': 'patch', 'reason': 'fix', 'blocking_findings': []}),
    )

    rc = main(
        [
            'decide',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-a',
            '--master-pyproject',
            str(master_py),
            '--base-pyproject',
            str(base_py),
            '--pr-pyproject',
            str(pr_py),
            '--record-out',
            str(record_out),
            '--judge-ran',
            '--model',
            'opus',
            '--provider',
            'anthropic',
        ]
    )
    assert rc == 0
    assert '- **Tier:** low' in record_out.read_text()


def test_the_fingerprint_command_fails_when_git_cannot_compute_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'out'))
    assert main(['fingerprint', '--base', 'no-such-ref-207']) != 0
    assert not (tmp_path / 'out').exists()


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


def _git_in(repo: Path, *args: str) -> None:
    subprocess.run(
        ['git', *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
    )


def _init_versioned_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in [k for k in os.environ if k.startswith('GIT_')]:
        monkeypatch.delenv(key, raising=False)
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git_in(repo, 'init', '-b', 'master')
    (repo / 'app.py').write_text('def greet() -> str:\n    return "hi"\n')
    (repo / 'pyproject.toml').write_text(SAMPLE_PYPROJECT)
    (repo / 'uv.lock').write_text(SAMPLE_UV_LOCK)
    (repo / 'CHANGELOG.md').write_text(
        '# Changelog\n\n## [10.0.2] - 2026-12-04\n\n### Fixed\n\n- Old fix.\n'
    )
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'base 10.0.2')
    return repo


def test_fingerprint_is_unchanged_when_rebumping_version_across_manifest_lock_and_changelog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_versioned_repo(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    _git_in(repo, 'checkout', '-b', 'pr')
    (repo / 'app.py').write_text('def greet() -> str:\n    return "hello"\n')
    (repo / 'pyproject.toml').write_text(
        SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"')
    )
    (repo / 'uv.lock').write_text(
        SAMPLE_UV_LOCK.replace(
            'name = "linkedin-jobs-scraper"\nversion = "10.0.2"',
            'name = "linkedin-jobs-scraper"\nversion = "10.0.3"',
        )
    )
    (repo / 'CHANGELOG.md').write_text(
        '# Changelog\n\n'
        '## [10.0.3] - 2026-12-07\n\n### Fixed\n\n- Better greeting.\n\n'
        '## [10.0.2] - 2026-12-04\n\n### Fixed\n\n- Old fix.\n'
    )
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'pr at 10.0.3')
    fp_initial = fingerprint('master')

    # Another PR ships 10.0.3 on master with its own code and changelog entry.
    _git_in(repo, 'checkout', 'master')
    (repo / 'other.py').write_text('x = 1\n')
    (repo / 'pyproject.toml').write_text(
        SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.3"')
    )
    (repo / 'uv.lock').write_text(
        SAMPLE_UV_LOCK.replace(
            'name = "linkedin-jobs-scraper"\nversion = "10.0.2"',
            'name = "linkedin-jobs-scraper"\nversion = "10.0.3"',
        )
    )
    (repo / 'CHANGELOG.md').write_text(
        '# Changelog\n\n'
        '## [10.0.3] - 2026-12-07\n\n### Added\n\n- Other feature.\n\n'
        '## [10.0.2] - 2026-12-04\n\n### Fixed\n\n- Old fix.\n'
    )
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'master releases 10.0.3')

    # PR merges master and re-bumps its own version to 10.0.4 across all three files.
    _git_in(repo, 'checkout', 'pr')
    subprocess.run(
        ['git', 'merge', '--no-commit', 'master'],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    (repo / 'pyproject.toml').write_text(
        SAMPLE_PYPROJECT.replace('version = "10.0.2"', 'version = "10.0.4"')
    )
    (repo / 'uv.lock').write_text(
        SAMPLE_UV_LOCK.replace(
            'name = "linkedin-jobs-scraper"\nversion = "10.0.2"',
            'name = "linkedin-jobs-scraper"\nversion = "10.0.4"',
        )
    )
    (repo / 'CHANGELOG.md').write_text(
        '# Changelog\n\n'
        '## [10.0.4] - 2026-12-08\n\n### Fixed\n\n- Better greeting.\n\n'
        '## [10.0.3] - 2026-12-07\n\n### Added\n\n- Other feature.\n\n'
        '## [10.0.2] - 2026-12-04\n\n### Fixed\n\n- Old fix.\n'
    )
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'merge master and rebump to 10.0.4')

    assert fingerprint('master') == fp_initial


@pytest.mark.parametrize(
    ('filename', 'replacement'),
    [
        ('pyproject.toml', ('strict = true', 'strict = false')),
        ('uv.lock', ('version = "1.64.4"', 'version = "1.65.0"')),
        ('CHANGELOG.md', ('- Better greeting.', '- Different release note.')),
    ],
    ids=['pyproject-non-version', 'uv-lock-dep-version', 'changelog-body'],
)
def test_non_version_edits_to_normalized_files_still_change_the_fingerprint(
    filename: str,
    replacement: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_versioned_repo(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    _git_in(repo, 'checkout', '-b', 'pr')
    (repo / 'CHANGELOG.md').write_text(
        '# Changelog\n\n'
        '## [10.0.3] - 2026-12-07\n\n### Fixed\n\n- Better greeting.\n\n'
        '## [10.0.2] - 2026-12-04\n\n### Fixed\n\n- Old fix.\n'
    )
    _git_in(repo, 'add', '.')
    _git_in(repo, 'commit', '-m', 'initial pr')
    before = fingerprint('master')

    target = repo / filename
    old, new = replacement
    target.write_text(target.read_text().replace(old, new, 1))
    _git_in(repo, 'add', filename)
    _git_in(repo, 'commit', '-m', f'edit {filename}')
    assert fingerprint('master') != before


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
    decision = decide(
        facts(verdict=HIGH_MAJOR, version='11.0.0', review_blocking=('leaks a token',))
    )
    assert not decision.passed
    assert not decision.peer_override
    assert 'review: leaks a token' in decision.problems


def test_a_high_risk_review_that_gave_no_result_fails() -> None:
    decision = decide(facts(verdict=HIGH_MAJOR, version='11.0.0', approval_fp='fp-a'))
    assert not decision.passed
    assert not decision.peer_override
    assert decision.problems == ('the high-risk review gave no result',)


def test_a_missing_verdict_fails_closed_even_when_maintainer_approved() -> None:
    decision = decide(facts(verdict=None, approval_fp='fp-a', fp='fp-a'))
    assert not decision.passed
    assert not decision.peer_override
    assert decision.problems == ('the judge gave no verdict',)


def test_maintainer_approval_overrides_judge_review_and_version_findings() -> None:
    verdict = Verdict('high', 'major', 'breaking', ('missing Live check',))
    decision = decide(
        facts(
            verdict=verdict,
            master='10.0.2',
            version='10.0.3',
            review_blocking=('leaks a token',),
            approval_fp='fp-a',
            fp='fp-a',
        )
    )
    assert decision.passed
    assert decision.peer_override
    assert decision.problems == ()
    assert any('missing Live check' in reason for reason in decision.reasons)
    assert any('leaks a token' in reason for reason in decision.reasons)
    assert any('10.0.3' in reason for reason in decision.reasons)


def test_maintainer_approval_overrides_low_risk_judge_findings_and_bump_mismatch() -> None:
    verdict = Verdict('low', 'minor', 'feature', ('missing Live check',))
    decision = decide(
        facts(verdict=verdict, master='10.0.2', version='10.0.3', approval_fp='fp-a', fp='fp-a')
    )
    assert decision.passed
    assert decision.peer_override
    assert decision.problems == ()


def test_stale_maintainer_approval_does_not_override_findings() -> None:
    verdict = Verdict('low', 'patch', 'fix', ('missing Live check',))
    decision = decide(facts(verdict=verdict, approval_fp='fp-old', fp='fp-new'))
    assert not decision.passed
    assert not decision.peer_override
    assert decision.problems == ('judge: missing Live check',)


def test_decide_cli_emits_peer_override_output_when_maintainer_approves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = tmp_path / 'comments.json'
    comments.write_text('[]')
    master_py = tmp_path / 'master.toml'
    pr_py = tmp_path / 'pr.toml'
    master_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.2"\n')
    pr_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.3"\n')
    record_out = tmp_path / 'record.md'
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    monkeypatch.setenv(
        'JUDGE',
        json.dumps(
            {
                'tier': 'low',
                'bump': 'minor',
                'reason': 'feature',
                'blocking_findings': ['missing Live check'],
            }
        ),
    )

    rc = main(
        [
            'decide',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-a',
            '--approval-fingerprint',
            'fp-a',
            '--master-pyproject',
            str(master_py),
            '--pr-pyproject',
            str(pr_py),
            '--record-out',
            str(record_out),
            '--judge-ran',
        ]
    )
    assert rc == 0
    values = dict(line.split('=', 1) for line in out.read_text().splitlines())
    assert values['peer_override'] == 'true'
    assert 'fp=fp-a' in values['peer_override_description']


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


JUDGE_JSON = '{"tier": "high", "bump": "none", "reason": "r", "blocking_findings": ["x"]}'


@pytest.mark.parametrize(
    'output',
    [f'```json\n{JUDGE_JSON}\n```', f'```\n{JUDGE_JSON}\n```\n', f'\n```json\n{JUDGE_JSON}\n```  '],
    ids=['json-fence', 'bare-fence', 'padded'],
)
def test_one_markdown_fence_around_the_judges_output_is_unwrapped(output: str) -> None:
    assert parse_verdict(output) == Verdict('high', 'none', 'r', ('x',))


@pytest.mark.parametrize(
    'output',
    [
        f'Here is the verdict:\n```json\n{JUDGE_JSON}\n```',
        f'```json\n{JUDGE_JSON}',
        f'`{JUDGE_JSON}`',
    ],
    ids=['prose-before', 'unclosed', 'inline-code'],
)
def test_output_that_is_more_than_one_fenced_json_object_fails(output: str) -> None:
    assert parse_verdict(output) is None


def test_the_reviewers_fenced_output_is_unwrapped_and_its_schema_still_checked() -> None:
    finding = 'a.py:3: a ```code``` sample'
    fenced = f'```json\n{{"blocking_findings": ["{finding}"]}}\n```'
    assert parse_findings(fenced) == (finding,)
    assert parse_findings('```json\n{"blocking_findings": [3]}\n```') is None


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
    planned = plan(pull(205), record, 'fp-a')
    assert planned.reuse == record
    assert not planned.run_judge


def test_a_real_change_reruns_the_models_on_the_changes_since_the_last_review() -> None:
    planned = plan(pull(205), parse_record([record_comment(RECORD_BODY)]), 'fp-b')
    assert planned.reuse is None
    assert planned.run_judge
    assert planned.since_sha == 'sha-1'


def test_a_record_posted_by_anyone_but_the_workflow_is_ignored() -> None:
    assert parse_record([record_comment(RECORD_BODY, login='spinlud-bot')]) is None


def test_the_first_run_reviews_the_whole_pr() -> None:
    planned = plan(pull(196), None, 'fp-a')
    assert planned.run_judge
    assert planned.since_sha is None


def test_an_unknown_fingerprint_reuses_nothing() -> None:
    record = Record('fp-a', 'sha-1', LOW_PATCH)
    assert plan(pull(205), record, None).reuse is None


def test_a_high_risk_record_without_a_review_is_not_reused() -> None:
    record = Record('fp-a', 'sha-1', HIGH_MAJOR, reviewed=False)
    planned = plan(pull(205), record, 'fp-a')
    assert planned.reuse is None
    assert planned.run_judge


def test_a_record_with_open_judge_blocking_findings_is_not_reused() -> None:
    blocked_low = Record(
        'fp-a',
        'sha-1',
        Verdict('low', 'patch', 'fix', ('LinkedIn-facing change without a Live check',)),
    )
    planned_low = plan(pull(205), blocked_low, 'fp-a')
    assert planned_low.reuse is None
    assert planned_low.run_judge
    assert planned_low.since_sha is None

    blocked_high = Record(
        'fp-a',
        'sha-1',
        Verdict('high', 'major', 'breaking', ('LinkedIn-facing change without a Live check',)),
        reviewed=True,
    )
    planned_high = plan(pull(205), blocked_high, 'fp-a')
    assert planned_high.reuse is None
    assert planned_high.run_judge
    assert planned_high.since_sha == 'sha-1'


def test_ci_record_serializes_and_parses_audit_metadata() -> None:
    record = Record(
        'fp-a',
        'sha-2',
        LOW_PATCH,
        reviewed=False,
        review_blocking=(),
        round=3,
        model='opus',
        provider='anthropic',
        timestamp='2026-12-08T12:00:00Z',
        reasons=('judge: low risk, patch bump. a fix with a failing-first test',),
    )
    rendered = render_record(record, '### Review: passed\n')
    payload = json.loads(rendered[len('<!-- risk-review ') :].split(' -->', 1)[0])
    assert payload['reasons'] == ['judge: low risk, patch bump. a fix with a failing-first test']
    parsed = parse_record([record_comment(rendered)])
    assert parsed == record
    assert parsed is not None
    assert (parsed.round, parsed.model, parsed.provider, parsed.timestamp, parsed.reasons) == (
        3,
        'opus',
        'anthropic',
        '2026-12-08T12:00:00Z',
        ('judge: low risk, patch bump. a fix with a failing-first test',),
    )


def test_parse_record_defaults_missing_reasons_for_older_records() -> None:
    parsed = parse_record([record_comment(RECORD_BODY)])
    assert parsed is not None
    assert parsed.reasons == ()


def test_decide_cli_records_audit_metadata_and_increments_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = tmp_path / 'comments.json'
    comments.write_text(json.dumps([record_comment(RECORD_BODY)]))
    master_py = tmp_path / 'master.toml'
    pr_py = tmp_path / 'pr.toml'
    master_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.2"\n')
    pr_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.3"\n')
    record_out = tmp_path / 'record.md'
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    monkeypatch.setenv(
        'JUDGE',
        json.dumps({'tier': 'low', 'bump': 'patch', 'reason': 'fix', 'blocking_findings': []}),
    )

    rc = main(
        [
            'decide',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-b',
            '--master-pyproject',
            str(master_py),
            '--pr-pyproject',
            str(pr_py),
            '--record-out',
            str(record_out),
            '--judge-ran',
            '--model',
            'opus',
            '--provider',
            'anthropic',
            '--timestamp',
            '2026-12-08T12:30:00Z',
        ]
    )
    assert rc == 0
    saved = parse_record([record_comment(record_out.read_text())])
    assert saved is not None
    assert (saved.round, saved.model, saved.provider, saved.timestamp, saved.reasons) == (
        2,
        'opus',
        'anthropic',
        '2026-12-08T12:30:00Z',
        ('judge: low risk, patch bump. fix',),
    )


def test_decide_cli_records_claude_opus_when_no_model_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = tmp_path / 'comments.json'
    comments.write_text('[]')
    master_py = tmp_path / 'master.toml'
    pr_py = tmp_path / 'pr.toml'
    master_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.2"\n')
    pr_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.3"\n')
    record_out = tmp_path / 'record.md'
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'out'))
    monkeypatch.setenv(
        'JUDGE',
        json.dumps({'tier': 'low', 'bump': 'patch', 'reason': 'fix', 'blocking_findings': []}),
    )
    argv = ['decide', '--pull', str(FIXTURES / 'pr-205-pull.json'), '--comments', str(comments)]
    argv += ['--fingerprint', 'fp-a', '--master-pyproject', str(master_py)]
    argv += ['--pr-pyproject', str(pr_py), '--record-out', str(record_out), '--judge-ran']
    assert main(argv) == 0
    saved = parse_record([record_comment(record_out.read_text())])
    assert saved is not None
    assert (saved.model, saved.provider) == ('opus', 'anthropic')


def test_decide_cli_updates_reasons_in_hidden_record_on_maintainer_override_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = Record(
        'fp-a',
        'sha-1',
        HIGH_MAJOR,
        reviewed=True,
        review_blocking=('leaks a token',),
        round=1,
        model='opus',
        provider='anthropic',
        timestamp='2026-12-08T12:00:00Z',
        reasons=('judge: high risk, major bump. removes chrome_options',),
    )
    comments = tmp_path / 'comments.json'
    comments.write_text(json.dumps([record_comment(render_record(prior, '### Review: failed\n'))]))
    master_py = tmp_path / 'master.toml'
    pr_py = tmp_path / 'pr.toml'
    master_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "10.0.2"\n')
    pr_py.write_text('[project]\nname = "linkedin-jobs-scraper"\nversion = "11.0.0"\n')
    record_out = tmp_path / 'record.md'
    out = tmp_path / 'out'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))

    rc = main(
        [
            'decide',
            '--pull',
            str(FIXTURES / 'pr-205-pull.json'),
            '--comments',
            str(comments),
            '--fingerprint',
            'fp-a',
            '--approval-fingerprint',
            'fp-a',
            '--master-pyproject',
            str(master_py),
            '--pr-pyproject',
            str(pr_py),
            '--record-out',
            str(record_out),
        ]
    )
    assert rc == 0
    saved = parse_record([record_comment(record_out.read_text())])
    assert saved is not None
    assert saved.round == 1
    assert saved.reasons == (
        'judge: high risk, major bump. removes chrome_options',
        'overridden by maintainer approval: review: leaks a token',
    )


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


def test_every_model_step_of_the_review_workflow_runs_for_the_factory_app() -> None:
    workflow = Path(__file__).resolve().parents[2] / '.github' / 'workflows' / 'review.yml'
    steps = workflow.read_text().split('uses: anthropics/claude-code-action@')[1:]
    assert len(steps) == 2
    for step in steps:
        inputs = step.split('prompt: |', 1)[0]
        assert f'allowed_bots: {FACTORY_APP.removesuffix("[bot]")}\n' in inputs
