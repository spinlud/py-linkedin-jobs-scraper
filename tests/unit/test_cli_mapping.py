"""Offline tests for CLI to domain-object mapping (linkedin_jobs_scraper.cli.mapping).

Pure translation: no network, no browser, no credentials.
"""

from __future__ import annotations

from enum import Enum

import pytest

from linkedin_jobs_scraper.cli.args import parse_args
from linkedin_jobs_scraper.cli.mapping import (
    EXPERIENCE_CHOICES,
    SORT_CHOICES,
    TIME_CHOICES,
    TYPE_CHOICES,
    WORKPLACE_CHOICES,
    _member_to_kebab,
    build_locations,
    build_post_query,
    build_query,
    build_query_filters,
    build_query_options,
    build_scraper_kwargs,
    describe_locations,
)
from linkedin_jobs_scraper.filters import (
    ExperienceLevelFilters,
    OnSiteOrRemoteFilters,
    PostSortFilters,
    TimeFilters,
    TypeFilters,
)
from linkedin_jobs_scraper.query import Location, Query, QueryFilters, QueryOptions

ENUM_CHOICE_CASES = [
    (TimeFilters, TIME_CHOICES),
    (TypeFilters, TYPE_CHOICES),
    (PostSortFilters, SORT_CHOICES),
    (ExperienceLevelFilters, EXPERIENCE_CHOICES),
    (OnSiteOrRemoteFilters, WORKPLACE_CHOICES),
]


@pytest.mark.parametrize('enum_cls, choices', ENUM_CHOICE_CASES)
def test_every_member_roundtrips_through_a_kebab_token(
    enum_cls: type[Enum], choices: dict[str, Enum]
) -> None:
    # Every member is reachable by exactly one token, and the map has no extras.
    assert set(choices.values()) == set(enum_cls)
    assert len(choices) == len(list(enum_cls))
    for token, member in choices.items():
        assert _member_to_kebab(member.name) == token


def test_list_filter_accepts_comma_and_repeated_forms() -> None:
    comma = build_query_filters(parse_args(['jobs', 'x', '--type', 'full-time,contract']))
    repeated = build_query_filters(
        parse_args(['jobs', 'x', '--type', 'full-time', '--type', 'contract'])
    )
    expected = [TypeFilters.FULL_TIME, TypeFilters.CONTRACT]

    assert comma is not None
    assert repeated is not None
    assert comma.type == expected
    assert repeated.type == expected


def test_workplace_lands_in_on_site_or_remote() -> None:
    filters = build_query_filters(parse_args(['jobs', 'x', '--workplace', 'remote,hybrid']))
    assert filters is not None
    assert filters.on_site_or_remote == [OnSiteOrRemoteFilters.REMOTE, OnSiteOrRemoteFilters.HYBRID]


def test_experience_uses_the_five_value_scale() -> None:
    filters = build_query_filters(
        parse_args(['jobs', 'x', '--experience', 'entry-level,senior,manager,director,executive'])
    )
    assert filters is not None
    assert filters.experience == list(ExperienceLevelFilters)


def test_boolean_toggle_filters() -> None:
    on = build_query_filters(
        parse_args(['jobs', 'x', '--easy-apply', '--under-10-applicants', '--verified'])
    )
    assert on is not None
    assert on.easy_apply is True
    assert on.under_10_applicants is True
    assert on.verified is True

    off = build_query_filters(parse_args(['jobs', 'x', '--time', 'day']))
    assert off is not None
    assert off.easy_apply is False
    assert off.under_10_applicants is False
    assert off.verified is False


def test_company_id_flag() -> None:
    filters = build_query_filters(parse_args(['jobs', 'x', '--company-id', '1441']))
    assert filters is not None
    assert filters.company_id == '1441'


@pytest.mark.parametrize(
    'argv',
    [
        ['--relevance', 'recent'],
        ['--salary', '80k'],
        ['--industry', 'banking'],
        ['--job-function', 'engineering'],
        ['--benefits', 'medical'],
        ['--commitments', 'work-life-balance'],
        ['--experience', 'mid-senior'],
        ['--experience', 'associate'],
        ['--type', 'temporary'],
        ['--type', 'other'],
    ],
)
def test_removed_filter_flags_and_values_are_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        parse_args(['jobs', 'x', *argv])
    assert exc_info.value.code == 2


def test_build_query_filters_returns_none_without_filters() -> None:
    assert build_query_filters(parse_args(['jobs', 'x'])) is None


def test_only_provided_filter_fields_are_set() -> None:
    filters = build_query_filters(parse_args(['jobs', 'x', '--time', 'week']))
    assert filters is not None
    assert filters.time is TimeFilters.WEEK
    # Scalars the user did not give stay None; list fields normalize to empty lists.
    assert filters.company_jobs_url is None
    assert filters.company_id is None
    assert filters.type == []
    assert filters.experience == []
    assert filters.on_site_or_remote == []


def test_build_query_and_options_shape() -> None:
    query = build_query(
        parse_args(
            [
                'jobs',
                'python',
                '--location',
                'Remote',
                '--limit',
                '10',
                '--apply-link',
                '--skip-promoted-jobs',
                '--page-offset',
                '1',
                '--time',
                'day',
            ]
        )
    )

    assert isinstance(query, Query)
    assert query.query == 'python'
    options = query.options
    assert isinstance(options, QueryOptions)
    assert options.limit == 10
    assert options.locations == ['Remote']
    assert options.apply_link is True
    assert options.skip_promoted_jobs is True
    assert options.page_offset == 1
    assert isinstance(options.filters, QueryFilters)
    assert options.filters.time is TimeFilters.DAY


def test_build_query_options_without_filters_leaves_filters_none() -> None:
    options = build_query_options(parse_args(['jobs', 'python']))
    assert options.filters is None


def test_geo_id_becomes_location_object_with_id_label() -> None:
    locations = build_locations(parse_args(['jobs', 'x', '--geo-id', '90000070']))
    assert locations is not None
    assert len(locations) == 1
    location = locations[0]
    assert isinstance(location, Location)
    assert location.geo_id == '90000070'
    assert location.label == '90000070'


def test_plain_location_stays_a_string() -> None:
    locations = build_locations(parse_args(['jobs', 'x', '--location', 'New York']))
    assert locations == ['New York']


def test_build_locations_none_when_absent() -> None:
    assert build_locations(parse_args(['jobs', 'x'])) is None


def test_build_scraper_kwargs_defaults() -> None:
    kwargs = build_scraper_kwargs(parse_args(['jobs', 'python']))
    assert kwargs['headless'] is True
    assert kwargs['adaptive_slow_mo'] is True
    assert 'max_workers' not in kwargs
    assert 'chrome_options' not in kwargs


def test_build_scraper_kwargs_flags_and_passthrough() -> None:
    kwargs = build_scraper_kwargs(
        parse_args(
            [
                'jobs',
                'python',
                '--no-headless',
                '--no-adaptive-slow-mo',
                '--slow-mo',
                '1.5',
                '--page-load-timeout',
                '30',
                '--chrome-user-data-dir',
                '/tmp/profile',
                '--interactive-login',
            ]
        )
    )

    assert kwargs['headless'] is False
    assert kwargs['adaptive_slow_mo'] is False
    assert kwargs['slow_mo'] == 1.5
    assert kwargs['page_load_timeout'] == 30
    assert kwargs['chrome_user_data_dir'] == '/tmp/profile'
    assert kwargs['interactive_login'] is True
    assert 'max_workers' not in kwargs
    assert 'chrome_options' not in kwargs
    assert 'chrome_executable_path' not in kwargs
    assert 'chrome_binary_location' not in kwargs


@pytest.mark.parametrize('flag', ['--chrome-executable-path', '--chrome-binary-location'])
@pytest.mark.parametrize('command', [['jobs', 'python'], ['job', '123456789'], ['login']])
def test_a_removed_browser_flag_is_refused(command: list[str], flag: str) -> None:
    with pytest.raises(SystemExit):
        parse_args([*command, flag, '/bin/chrome'])


# --- describe_locations ---------------------------------------------------


def test_describe_locations_defaults_to_the_account_location() -> None:
    assert describe_locations(parse_args(['jobs', 'x'])) == ['']


def test_describe_locations_lists_location_names_in_order() -> None:
    labels = describe_locations(
        parse_args(['jobs', 'x', '--location', 'London', '--location', 'Berlin'])
    )
    assert labels == ['London', 'Berlin']


def test_describe_locations_renders_geo_ids() -> None:
    labels = describe_locations(
        parse_args(['jobs', 'x', '--geo-id', '90000070', '--geo-id', '12345'])
    )
    assert labels == ['geoId:90000070', 'geoId:12345']


# --- build_post_query -----------------------------------------------------


def test_post_query_has_the_defaults_of_the_library() -> None:
    query = build_post_query(parse_args(['posts', 'engineer']))
    query.validate()

    assert query.query == 'engineer'
    assert query.limit == 25
    assert query.filters.time is None
    assert query.filters.sort_by is PostSortFilters.LATEST
    assert query.filters.job_posts_only is True
    assert query.filters.author_title is None
    assert query.filters.author_company_id == []


def test_post_query_carries_every_option() -> None:
    query = build_post_query(
        parse_args(
            [
                'posts',
                'engineer',
                '--limit=0',
                '--time=week',
                '--sort=top',
                '--all-posts',
                '--author-title=Recruiter',
                '--author-company-id=1001,1002',
            ]
        )
    )
    query.validate()

    assert query.limit == 0
    assert query.filters.time is TimeFilters.WEEK
    assert query.filters.sort_by is PostSortFilters.TOP
    assert query.filters.job_posts_only is False
    assert query.filters.author_title == 'Recruiter'
    assert query.filters.author_company_id == ['1001', '1002']


def test_an_empty_author_title_is_refused_rather_than_dropped() -> None:
    with pytest.raises(ValueError, match='author_title'):
        build_post_query(parse_args(['posts', 'engineer', '--author-title='])).validate()
