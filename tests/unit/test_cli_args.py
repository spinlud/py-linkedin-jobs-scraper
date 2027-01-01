"""Offline tests for CLI argument parsing (linkedin_jobs_scraper.cli.args).

Pure argparse logic: no network, no browser, no credentials.
"""

from __future__ import annotations

import pytest

from linkedin_jobs_scraper.cli.args import CliConfig, parse_args


def test_full_search_line_produces_expected_config() -> None:
    config = parse_args(
        [
            'jobs',
            'python developer',
            '--location',
            'Remote',
            '--limit',
            '50',
            '--apply-link',
            '--skip-promoted-jobs',
            '--page-offset',
            '2',
            '--time',
            'week',
            '--type',
            'full-time',
            '--experience',
            'senior',
            '--workplace',
            'remote',
        ]
    )

    assert isinstance(config, CliConfig)
    assert config.subcommand == 'jobs'
    assert config.query == 'python developer'
    assert config.location == ['Remote']
    assert config.geo_id == []
    assert config.limit == 50
    assert config.apply_link is True
    assert config.skip_promoted_jobs is True
    assert config.page_offset == 2
    assert config.time == 'week'
    assert config.type == ['full-time']
    assert config.experience == ['senior']
    assert config.workplace == ['remote']


def test_toggle_and_company_flags_parse_into_config() -> None:
    config = parse_args(
        [
            'jobs',
            'python',
            '--company-id',
            '1441',
            '--easy-apply',
            '--under-10-applicants',
            '--verified',
        ]
    )

    assert config.company_id == '1441'
    assert config.easy_apply is True
    assert config.under_10_applicants is True
    assert config.verified is True


def test_toggle_flags_default_false() -> None:
    config = parse_args(['jobs', 'python'])
    assert config.company_id is None
    assert config.easy_apply is False
    assert config.under_10_applicants is False
    assert config.verified is False


def test_company_id_and_company_jobs_url_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(
            ['jobs', 'python', '--company-id', '1', '--company-jobs-url', 'https://x/?f_C=1']
        )
    assert exc_info.value.code == 2


def test_location_accepts_a_numeric_geo_id() -> None:
    assert parse_args(['jobs', 'python', '--location', '101282230']).location == ['101282230']


def test_location_and_geo_id_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(['jobs', 'python', '--location', 'X', '--geo-id', '123'])
    assert exc_info.value.code == 2


def test_invalid_filter_choice_exits() -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(['jobs', 'python', '--type', 'bogus'])
    assert exc_info.value.code == 2


def test_verbose_count() -> None:
    assert parse_args(['jobs', 'python']).verbose == 0
    assert parse_args(['-v', 'jobs', 'python']).verbose == 1
    assert parse_args(['-vv', 'jobs', 'python']).verbose == 2


def test_scrape_job_requires_positional_id() -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(['job'])
    assert exc_info.value.code == 2

    config = parse_args(['job', '4055815184'])
    assert config.subcommand == 'job'
    assert config.url_or_id == '4055815184'


def test_no_color_accepted_before_or_after_each_subcommand() -> None:
    assert parse_args(['--no-color', 'jobs', 'python']).no_color is True
    assert parse_args(['jobs', 'python', '--no-color']).no_color is True

    assert parse_args(['--no-color', 'job', '123']).no_color is True
    assert parse_args(['job', '123', '--no-color']).no_color is True

    login_before = parse_args(['--no-color', 'login', '--chrome-user-data-dir', '/tmp/p'])
    login_after = parse_args(['login', '--chrome-user-data-dir', '/tmp/p', '--no-color'])
    assert login_before.no_color is True
    assert login_after.no_color is True


def test_no_color_defaults_to_false_when_omitted() -> None:
    assert parse_args(['jobs', 'python']).no_color is False
    assert parse_args(['job', '123']).no_color is False
    assert parse_args(['login', '--chrome-user-data-dir', '/tmp/p']).no_color is False


def test_login_chrome_profile_is_optional() -> None:
    assert parse_args(['login']).chrome_user_data_dir is None

    config = parse_args(['login', '--chrome-user-data-dir', '/tmp/profile'])
    assert config.subcommand == 'login'
    assert config.chrome_user_data_dir == '/tmp/profile'


@pytest.mark.parametrize('flag', ['--chrome-profile', '--chrome-user-data-dir'])
def test_chrome_profile_flag_and_alias_set_the_same_field(flag: str) -> None:
    assert parse_args(['login', flag, '/tmp/p']).chrome_user_data_dir == '/tmp/p'
    assert parse_args(['jobs', 'python', flag, '/tmp/p']).chrome_user_data_dir == '/tmp/p'
    assert parse_args(['job', '123', flag, '/tmp/p']).chrome_user_data_dir == '/tmp/p'


def test_chrome_profile_is_optional_for_scrape_subcommands() -> None:
    assert parse_args(['jobs', 'python']).chrome_user_data_dir is None
    assert parse_args(['job', '123']).chrome_user_data_dir is None


# --- posts ----------------------------------------------------------------


def test_posts_defaults() -> None:
    config = parse_args(['posts', 'software engineer'])

    assert config.subcommand == 'posts'
    assert config.query == 'software engineer'
    assert config.limit == 25
    assert config.time is None
    assert config.sort == 'latest'
    assert config.all_posts is False
    assert config.author_title is None
    assert config.author_company_id == []


def test_posts_full_line_produces_expected_config() -> None:
    config = parse_args(
        [
            'posts',
            'software engineer',
            '--limit',
            '0',
            '--time',
            'day',
            '--sort',
            'top',
            '--all-posts',
            '--author-title',
            'Head of Talent',
            '--author-company-id',
            '1001, 1002',
            '--author-company-id',
            '1003',
            # Shared with the other subcommands
            '--slow-mo',
            '2',
            '--chrome-profile',
            '/tmp/p',
            '--fields',
            'link,text',
            '-f',
            'csv',
            '--raw',
            '--no-color',
        ]
    )

    assert config.limit == 0
    assert config.time == 'day'
    assert config.sort == 'top'
    assert config.all_posts is True
    assert config.author_title == 'Head of Talent'
    assert config.author_company_id == ['1001', '1002', '1003']
    assert config.slow_mo == 2
    assert config.chrome_user_data_dir == '/tmp/p'
    assert config.fields == ['link', 'text']
    assert config.out_format == 'csv'
    assert config.raw is True
    assert config.no_color is True


@pytest.mark.parametrize(
    'value',
    ['', ' ', ',', '1001,', ',1001', '1001,,1002', 'acme', '1001,acme', '-1', '1.5', '\u0661'],
)
def test_posts_author_company_id_refuses_a_token_that_is_not_a_number(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(['posts', 'engineer', f'--author-company-id={value}'])

    assert exc_info.value.code == 2
    assert 'argument --author-company-id: invalid id' in capsys.readouterr().err


@pytest.mark.parametrize(
    'arguments',
    [
        [],
        ['engineer', '--sort', 'oldest'],
        ['engineer', '--time', 'year'],
        ['engineer', '--location', 'London'],
    ],
)
def test_posts_refuses_what_it_does_not_take(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(['posts', *arguments])
    assert exc_info.value.code == 2
