"""PostQuery and its filters: defaults, validation, and the Content search url they build."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from linkedin_jobs_scraper.filters import PostSortFilters, TimeFilters
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import PostQuery, PostQueryFilters

ALL_POSTS = {'job_posts_only': False, 'sort_by': PostSortFilters.TOP}


def _params(**filters: Any) -> dict[str, list[str]]:  # type: ignore[explicit-any]  # any filter
    url = LinkedinScraper._build_posts_url(
        PostQuery('c++ dev', filters=PostQueryFilters(**filters))
    )
    return parse_qs(urlparse(url).query, keep_blank_values=True)


def test_a_query_without_filters_gets_the_default_ones() -> None:
    query = PostQuery('engineer')
    query.validate()

    assert query.limit == 25
    assert query.filters.job_posts_only is True
    assert query.filters.sort_by is PostSortFilters.LATEST
    assert query.filters.time is None
    assert query.filters.author_title is None
    assert query.filters.author_company_id == []


@pytest.mark.parametrize('query', ['', ' \n', None, 1])
def test_a_query_must_hold_keywords(query: Any) -> None:  # type: ignore[explicit-any]  # wrong types
    with pytest.raises(ValueError, match='Parameter query'):
        PostQuery(query).validate()


@pytest.mark.parametrize('limit', [-1, 1.5, '5', None, True])
def test_a_limit_must_be_a_positive_integer(limit: Any) -> None:  # type: ignore[explicit-any]  # wrong types
    with pytest.raises(ValueError, match='Parameter limit'):
        PostQuery('engineer', limit=limit).validate()


def test_a_limit_of_zero_is_accepted() -> None:
    PostQuery('engineer', limit=0).validate()


def test_filters_must_be_post_filters() -> None:
    filters: Any = {'time': TimeFilters.DAY}  # type: ignore[explicit-any]  # a wrong type
    with pytest.raises(ValueError, match='Parameter filters'):
        PostQuery('engineer', filters=filters).validate()


@pytest.mark.parametrize(
    'name, value',
    [
        ('time', 'r86400'),
        ('sort_by', 'top'),
        ('sort_by', None),
        ('job_posts_only', 1),
        ('author_title', 7),
        ('author_title', ' '),
        ('author_company_id', 1035),
        ('author_company_id', ''),
        ('author_company_id', 'acme'),
        ('author_company_id', ['1035', '']),
        ('author_company_id', ['1035', '\u0661']),
    ],
)
def test_an_invalid_filter_is_refused_by_its_name(name: str, value: object) -> None:
    filters: dict[str, Any] = {name: value}  # type: ignore[explicit-any]  # any filter
    with pytest.raises(ValueError, match=f'Parameter {name}'):
        PostQuery('engineer', filters=PostQueryFilters(**filters)).validate()


def test_the_default_url_searches_the_latest_job_posts() -> None:
    url = LinkedinScraper._build_posts_url(PostQuery('c++ dev'))

    assert url.startswith('https://www.linkedin.com/search/results/content/?')
    assert _params() == {
        'keywords': ['c++ dev'],
        'contentType': ['["jobs"]'],
        'sortBy': ['["date_posted"]'],
        'origin': ['FACETED_SEARCH'],
    }


def test_a_url_without_filters_holds_the_keywords_only() -> None:
    assert _params(**ALL_POSTS) == {'keywords': ['c++ dev']}


def test_the_top_order_takes_no_parameter() -> None:
    assert 'sortBy' not in _params(sort_by=PostSortFilters.TOP)


@pytest.mark.parametrize(
    'time, expected',
    [
        (TimeFilters.DAY, ['past-24h']),
        (TimeFilters.WEEK, ['past-week']),
        (TimeFilters.MONTH, ['past-month']),
        (TimeFilters.ANY, None),
        (None, None),
    ],
)
def test_the_time_filter_is_the_date_posted(
    time: TimeFilters | None, expected: list[str] | None
) -> None:
    params = _params(time=time, **ALL_POSTS)

    assert params.get('datePosted') == expected
    assert ('origin' in params) == (expected is not None)


def test_the_author_title_is_plain_text() -> None:
    params = _params(author_title='Head of R&D', **ALL_POSTS)

    assert params['authorJobTitle'] == ['Head of R&D']
    assert params['origin'] == ['FACETED_SEARCH']


@pytest.mark.parametrize(
    'company_id, expected', [('1035', '["1035"]'), (['1035', '1441'], '["1035","1441"]')]
)
def test_the_author_companies_are_a_json_list(company_id: str | list[str], expected: str) -> None:
    assert _params(author_company_id=company_id)['authorCompany'] == [expected]
