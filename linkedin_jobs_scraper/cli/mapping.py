"""Pure translation from parsed CLI config into scraper domain objects.

No I/O and no browser here: every function takes a CliConfig and returns plain
domain values, so the mapping can be exercised without launching Chrome.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, TypedDict, TypeVar

from ..filters import (
    ExperienceLevelFilters,
    OnSiteOrRemoteFilters,
    PostSortFilters,
    TimeFilters,
    TypeFilters,
)
from ..query import Location, PostQuery, PostQueryFilters, Query, QueryFilters, QueryOptions

if TYPE_CHECKING:
    from .args import CliConfig


E = TypeVar('E', bound=Enum)


class ScraperKwargs(TypedDict):
    headless: bool
    slow_mo: float
    adaptive_slow_mo: bool
    page_load_timeout: int
    chrome_user_data_dir: str | None
    interactive_login: bool
    chrome_path: str | None
    proxy: str | None


class FilterKwargs(TypedDict, total=False):
    company_jobs_url: str
    company_id: str
    time: TimeFilters
    type: list[TypeFilters]
    experience: list[ExperienceLevelFilters]
    on_site_or_remote: list[OnSiteOrRemoteFilters]
    easy_apply: bool
    under_10_applicants: bool
    verified: bool


def _member_to_kebab(name: str) -> str:
    """Convert an enum member name into its kebab-case CLI token."""
    return name.lower().replace('_', '-')


def _kebab_map(enum_cls: type[E]) -> dict[str, E]:
    """Build a {kebab token: enum member} map generically from an enum class."""
    return {_member_to_kebab(member.name): member for member in enum_cls}


# Derived from the enum members so the CLI tokens cannot drift from the enums.
TIME_CHOICES = _kebab_map(TimeFilters)
TYPE_CHOICES = _kebab_map(TypeFilters)
EXPERIENCE_CHOICES = _kebab_map(ExperienceLevelFilters)
WORKPLACE_CHOICES = _kebab_map(OnSiteOrRemoteFilters)
SORT_CHOICES = _kebab_map(PostSortFilters)


def build_scraper_kwargs(config: CliConfig) -> ScraperKwargs:
    """Map browser flags onto LinkedinScraper.__init__ keyword arguments."""
    return {
        'headless': not config.no_headless,
        'slow_mo': config.slow_mo,
        'adaptive_slow_mo': not config.no_adaptive_slow_mo,
        'page_load_timeout': config.page_load_timeout,
        'chrome_user_data_dir': config.chrome_user_data_dir,
        'interactive_login': config.interactive_login,
        'chrome_path': config.chrome_path,
        'proxy': config.proxy,
    }


def build_locations(config: CliConfig) -> list[str | Location] | None:
    """Map --location to plain strings and --geo-id to Location objects.

    The two are mutually exclusive at the parser, so at most one list is populated.
    Returns None when neither is given, letting the scraper apply its own default.
    """
    locations: list[str | Location] = list(config.location)
    locations += [Location(geo_id=str(geo_id)) for geo_id in config.geo_id]
    return locations or None


def describe_locations(config: CliConfig) -> list[str]:
    """Human-readable location labels in the same order build_locations produces them.

    Each --location string appears as-is, then each --geo-id as 'geoId:<id>'. When neither
    is given the scraper searches the account's current location, labelled ''.
    """
    labels = list(config.location)
    labels += [f'geoId:{geo_id}' for geo_id in config.geo_id]
    return labels or ['']


def build_query_filters(config: CliConfig) -> QueryFilters | None:
    """Build QueryFilters from only the filters the user actually provided."""
    kwargs: FilterKwargs = {}

    if config.company_jobs_url is not None:
        kwargs['company_jobs_url'] = config.company_jobs_url
    if config.company_id is not None:
        kwargs['company_id'] = config.company_id
    if config.time is not None:
        kwargs['time'] = TIME_CHOICES[config.time]
    if config.type:
        kwargs['type'] = [TYPE_CHOICES[token] for token in config.type]
    if config.experience:
        kwargs['experience'] = [EXPERIENCE_CHOICES[token] for token in config.experience]
    if config.workplace:
        kwargs['on_site_or_remote'] = [WORKPLACE_CHOICES[token] for token in config.workplace]
    if config.easy_apply:
        kwargs['easy_apply'] = True
    if config.under_10_applicants:
        kwargs['under_10_applicants'] = True
    if config.verified:
        kwargs['verified'] = True

    if not kwargs:
        return None
    return QueryFilters(**kwargs)


def build_query_options(config: CliConfig) -> QueryOptions:
    """Assemble QueryOptions from the search options and filters."""
    return QueryOptions(
        limit=config.limit,
        locations=build_locations(config),
        filters=build_query_filters(config),
        apply_link=config.apply_link,
        skip_promoted_jobs=config.skip_promoted_jobs,
        page_offset=config.page_offset,
    )


def build_query(config: CliConfig) -> Query:
    """Build a Query for the jobs subcommand."""
    return Query(query=config.query, options=build_query_options(config))


def build_post_query(config: CliConfig) -> PostQuery:
    """Build a PostQuery for the posts subcommand."""
    return PostQuery(
        query=config.query,
        limit=config.limit,
        filters=PostQueryFilters(
            time=TIME_CHOICES[config.time] if config.time is not None else None,
            sort_by=SORT_CHOICES[config.sort],
            job_posts_only=not config.all_posts,
            author_title=config.author_title,
            author_company_id=config.author_company_id,
        ),
    )
