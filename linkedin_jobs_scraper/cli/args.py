"""Argument parsing for the linkedin_jobs_scraper command line interface.

Builds the argparse parser and reduces the parsed namespace into a typed CliConfig
dataclass the rest of the CLI consumes.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import os
from collections.abc import Collection
from dataclasses import dataclass, field

from ..strategies.posts_strategy import MAX_POSTS_CEILING
from .mapping import (
    EXPERIENCE_CHOICES,
    SORT_CHOICES,
    TIME_CHOICES,
    TYPE_CHOICES,
    WORKPLACE_CHOICES,
)

PACKAGE_DISTRIBUTION_NAME = 'linkedin-jobs-scraper'

DEFAULT_SLOW_MO = 0.8
DEFAULT_PAGE_LOAD_TIMEOUT = 20
DEFAULT_LIMIT = 25
DEFAULT_PAGE_OFFSET = 0
DEFAULT_SORT = 'latest'

OUTPUT_FORMATS = ('table', 'jsonl', 'json', 'csv')

# The proxy URL when --proxy is not given, so that a password stays out of the shell history
# and the process list
PROXY_ENV_VAR = 'LI_PROXY'


@dataclass
class CliConfig:
    """Typed view of the parsed command line, one flat record for every subcommand."""

    subcommand: str

    # Global
    quiet: bool = False
    verbose: int = 0
    no_color: bool = False

    # Driver
    no_headless: bool = False
    slow_mo: float = DEFAULT_SLOW_MO
    no_adaptive_slow_mo: bool = False
    page_load_timeout: int = DEFAULT_PAGE_LOAD_TIMEOUT
    chrome_user_data_dir: str | None = None
    interactive_login: bool = False
    chrome_path: str | None = None
    proxy: str | None = None

    # Output
    out_format: str | None = None
    out_path: str | None = None
    fields: list[str] | None = None
    all_fields: bool = False
    vertical: bool = False
    raw: bool = False

    # jobs and posts
    query: str = ''
    limit: int = DEFAULT_LIMIT
    time: str | None = None

    # jobs
    location: list[str] = field(default_factory=list)
    geo_id: list[str] = field(default_factory=list)
    apply_link: bool = False
    skip_promoted_jobs: bool = False
    page_offset: int = DEFAULT_PAGE_OFFSET
    company_jobs_url: str | None = None
    company_id: str | None = None
    type: list[str] = field(default_factory=list)
    experience: list[str] = field(default_factory=list)
    workplace: list[str] = field(default_factory=list)
    easy_apply: bool = False
    under_10_applicants: bool = False
    verified: bool = False

    # job
    url_or_id: str = ''

    # posts
    sort: str = DEFAULT_SORT
    all_posts: bool = False
    author_title: str | None = None
    author_company_id: list[str] = field(default_factory=list)


def _package_version() -> str:
    """Read the version from the installed distribution metadata, the single source."""
    try:
        return importlib.metadata.version(PACKAGE_DISTRIBUTION_NAME)
    except importlib.metadata.PackageNotFoundError:
        return 'unknown'


def _comma_separated_choice_action(allowed: Collection[str]) -> type[argparse.Action]:
    """Build an append action that also splits comma-separated tokens in one option.

    Each token is validated against the allowed kebab keys so `--type full-time,contract`
    and `--type full-time --type contract` both work and both reject unknown values.
    """

    class _Action(argparse.Action):
        def __call__(
            self,
            parser: argparse.ArgumentParser,
            namespace: argparse.Namespace,
            values: object,
            option_string: str | None = None,
        ) -> None:
            items: list[str] = list(getattr(namespace, self.dest) or [])
            for raw_token in str(values).split(','):
                token = raw_token.strip()
                if not token:
                    continue
                if token not in allowed:
                    choices = ', '.join(allowed)
                    parser.error(
                        f"argument {option_string}: invalid choice: '{token}' (choose from {choices})"
                    )
                items.append(token)
            setattr(namespace, self.dest, items)

    return _Action


class _NumericIdsAction(argparse.Action):
    """An append action that also splits comma-separated ids in one option.

    A token that is empty or not a number is refused: dropping it would search with fewer ids
    than were asked for, or with none at all.
    """

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        items: list[str] = list(getattr(namespace, self.dest) or [])
        for raw_token in str(values).split(','):
            token = raw_token.strip()
            if not token.isascii() or not token.isdigit():
                parser.error(f"argument {option_string}: invalid id: '{token}' (must be a number)")
            items.append(token)
        setattr(namespace, self.dest, items)


def _add_chrome_arguments(group: argparse._ArgumentGroup) -> None:
    group.add_argument(
        '--chrome-path',
        default=None,
        metavar='PATH',
        help='Chrome binary to drive (default: the installed Google Chrome)',
    )
    group.add_argument(
        '--proxy',
        default=None,
        metavar='URL',
        help=f'Proxy for every request, such as http://user:pass@host:8080 '
        f'(default: ${PROXY_ENV_VAR}, which keeps the password out of the shell history)',
    )


def _add_driver_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group('driver')
    group.add_argument(
        '--no-headless', action='store_true', help='Run Chrome with a visible window'
    )
    group.add_argument(
        '--slow-mo',
        type=float,
        default=DEFAULT_SLOW_MO,
        metavar='SECONDS',
        help='Floor on seconds slept between jobs, or between scrolls of posts '
        '(default: %(default)s)',
    )
    group.add_argument(
        '--no-adaptive-slow-mo',
        action='store_true',
        help='Keep slow-mo a fixed delay instead of adapting to 429s',
    )
    group.add_argument(
        '--page-load-timeout',
        type=int,
        default=DEFAULT_PAGE_LOAD_TIMEOUT,
        metavar='SECONDS',
        help='Page load timeout in seconds (default: %(default)s)',
    )
    group.add_argument(
        '--chrome-profile',
        '--chrome-user-data-dir',
        dest='chrome_user_data_dir',
        default=None,
        metavar='DIR',
        help='Chrome user data directory holding the LinkedIn session, kept across runs '
        '(default: ~/.lijs/chrome-profile when neither LI_RM_COOKIE with LI_BCOOKIE '
        'nor LI_AT_COOKIE is set)',
    )
    group.add_argument(
        '--interactive-login',
        action='store_true',
        help='Sign in by hand into the profile before scraping',
    )
    _add_chrome_arguments(group)


def _add_output_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group('output')
    group.add_argument(
        '-f',
        '--out-format',
        choices=OUTPUT_FORMATS,
        default=None,
        help='Output format (resolved from the destination when omitted)',
    )
    group.add_argument(
        '-o',
        '--out-path',
        default=None,
        metavar='PATH',
        help="Output destination; '-' means stdout",
    )
    group.add_argument(
        '--fields', default=None, metavar='FIELDS', help='Comma-separated list of fields to emit'
    )
    group.add_argument('--all-fields', action='store_true', help='Emit every available field')
    group.add_argument('--vertical', action='store_true', help='Render one field per line')
    group.add_argument('--raw', action='store_true', help='Emit the raw record unformatted')


def _add_search_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        'query',
        nargs='?',
        default='',
        help='Search keywords (required for a search to return results)',
    )

    locations = parser.add_mutually_exclusive_group()
    locations.add_argument(
        '--location',
        action='append',
        default=None,
        metavar='NAME',
        help='Location name (repeatable). Mutually exclusive with --geo-id',
    )
    locations.add_argument(
        '--geo-id',
        action='append',
        default=None,
        metavar='ID',
        help='LinkedIn geoId (repeatable). Mutually exclusive with --location',
    )

    options = parser.add_argument_group('options')
    options.add_argument(
        '--limit',
        type=int,
        default=DEFAULT_LIMIT,
        metavar='N',
        help='Maximum jobs to scrape, 0 for unlimited (default: %(default)s)',
    )
    options.add_argument(
        '--apply-link', action='store_true', help='Resolve the external apply link for each job'
    )
    options.add_argument('--skip-promoted-jobs', action='store_true', help='Skip promoted jobs')
    options.add_argument(
        '--page-offset',
        type=int,
        default=DEFAULT_PAGE_OFFSET,
        metavar='N',
        help='Number of result pages to skip (default: %(default)s)',
    )

    filters = parser.add_argument_group('filters')
    filters.add_argument('--time', choices=list(TIME_CHOICES), default=None, help='Time posted')
    company = filters.add_mutually_exclusive_group()
    company.add_argument(
        '--company-jobs-url',
        default=None,
        metavar='URL',
        help='LinkedIn company jobs url to extract the company filter from',
    )
    company.add_argument(
        '--company-id',
        default=None,
        metavar='ID',
        help='LinkedIn company id. Mutually exclusive with --company-jobs-url',
    )
    filters.add_argument(
        '--type',
        action=_comma_separated_choice_action(TYPE_CHOICES),
        default=None,
        metavar='TYPE',
        help=f'Employment type, repeatable or comma-separated: {", ".join(TYPE_CHOICES)}',
    )
    filters.add_argument(
        '--experience',
        action=_comma_separated_choice_action(EXPERIENCE_CHOICES),
        default=None,
        metavar='EXPERIENCE',
        help=f'Experience level, repeatable or comma-separated: {", ".join(EXPERIENCE_CHOICES)}',
    )
    filters.add_argument(
        '--workplace',
        action=_comma_separated_choice_action(WORKPLACE_CHOICES),
        default=None,
        metavar='WORKPLACE',
        help=f'Workplace type, repeatable or comma-separated: {", ".join(WORKPLACE_CHOICES)}',
    )
    filters.add_argument(
        '--easy-apply', action='store_true', help='Only jobs with LinkedIn Easy Apply'
    )
    filters.add_argument(
        '--under-10-applicants', action='store_true', help='Only jobs with fewer than 10 applicants'
    )
    filters.add_argument('--verified', action='store_true', help='Only verified jobs')


def _add_scrape_job_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        'url_or_id', metavar='URL-OR-ID', help="A job id or a '/jobs/view/<id>' url"
    )
    parser.add_argument(
        '--apply-link', action='store_true', help='Resolve the external apply link for the job'
    )


def _add_posts_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('query', help='Search keywords')

    options = parser.add_argument_group('options')
    options.add_argument(
        '--limit',
        type=int,
        default=DEFAULT_LIMIT,
        metavar='N',
        help=f'Maximum posts to scrape, 0 for as many as {MAX_POSTS_CEILING} '
        '(default: %(default)s)',
    )
    options.add_argument(
        '--sort',
        choices=list(SORT_CHOICES),
        default=DEFAULT_SORT,
        help='Order of the posts (default: %(default)s)',
    )

    filters = parser.add_argument_group('filters')
    filters.add_argument('--time', choices=list(TIME_CHOICES), default=None, help='Time posted')
    filters.add_argument(
        '--all-posts',
        action='store_true',
        help="Search every post, not only those LinkedIn classifies as 'Job posts'",
    )
    filters.add_argument(
        '--author-title',
        default=None,
        metavar='TITLE',
        help="Job title of the author, such as 'Recruiter'",
    )
    filters.add_argument(
        '--author-company-id',
        action=_NumericIdsAction,
        default=None,
        metavar='ID',
        help='LinkedIn id of the company the author works at, repeatable or comma-separated',
    )


def _add_login_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        '--chrome-profile',
        '--chrome-user-data-dir',
        dest='chrome_user_data_dir',
        default=None,
        metavar='DIR',
        help='Chrome user data directory holding the LinkedIn session, created or reused '
        '(default: ~/.lijs/chrome-profile)',
    )
    _add_chrome_arguments(parser.add_argument_group('driver'))


def build_parser() -> argparse.ArgumentParser:
    """Build the full argparse parser with all subcommands and flags."""
    # --no-color lives on a shared parent so it is accepted before or after the
    # subcommand. SUPPRESS keeps argparse from writing the attribute when the flag
    # is absent, so one parser's value is never clobbered by the other's default.
    color_parent = argparse.ArgumentParser(add_help=False)
    color_parent.add_argument(
        '--no-color', action='store_true', default=argparse.SUPPRESS, help='Disable coloured output'
    )

    parser = argparse.ArgumentParser(
        description='Scrape public LinkedIn job postings and hiring posts from the command line.',
        parents=[color_parent],
    )

    parser.add_argument('--quiet', action='store_true', help='Suppress non-error output')
    parser.add_argument(
        '-v', '--verbose', action='count', default=0, help='Increase verbosity (repeatable)'
    )
    parser.add_argument('--version', action='version', version=f'%(prog)s {_package_version()}')

    subparsers = parser.add_subparsers(dest='subcommand', required=True)

    jobs = subparsers.add_parser('jobs', help='Search and scrape jobs', parents=[color_parent])
    _add_driver_arguments(jobs)
    _add_output_arguments(jobs)
    _add_search_arguments(jobs)

    job = subparsers.add_parser(
        'job', help='Scrape a single job by url or id', parents=[color_parent]
    )
    _add_driver_arguments(job)
    _add_output_arguments(job)
    _add_scrape_job_arguments(job)

    posts = subparsers.add_parser(
        'posts', help='Search and scrape hiring posts', parents=[color_parent]
    )
    _add_driver_arguments(posts)
    _add_output_arguments(posts)
    _add_posts_arguments(posts)

    login = subparsers.add_parser(
        'login', help='Sign in once into a reusable Chrome profile', parents=[color_parent]
    )
    _add_login_arguments(login)

    return parser


def _namespace_to_config(namespace: argparse.Namespace) -> CliConfig:
    """Reduce the parsed namespace into a CliConfig, filling absent attrs with defaults."""
    raw_fields = getattr(namespace, 'fields', None)
    fields = None
    if raw_fields:
        fields = [name.strip() for name in raw_fields.split(',') if name.strip()]

    return CliConfig(
        subcommand=namespace.subcommand,
        quiet=getattr(namespace, 'quiet', False),
        verbose=getattr(namespace, 'verbose', 0),
        no_color=getattr(namespace, 'no_color', False),
        no_headless=getattr(namespace, 'no_headless', False),
        slow_mo=getattr(namespace, 'slow_mo', DEFAULT_SLOW_MO),
        no_adaptive_slow_mo=getattr(namespace, 'no_adaptive_slow_mo', False),
        page_load_timeout=getattr(namespace, 'page_load_timeout', DEFAULT_PAGE_LOAD_TIMEOUT),
        chrome_user_data_dir=getattr(namespace, 'chrome_user_data_dir', None),
        interactive_login=getattr(namespace, 'interactive_login', False),
        chrome_path=getattr(namespace, 'chrome_path', None),
        proxy=getattr(namespace, 'proxy', None) or os.environ.get(PROXY_ENV_VAR) or None,
        out_format=getattr(namespace, 'out_format', None),
        out_path=getattr(namespace, 'out_path', None),
        fields=fields,
        all_fields=getattr(namespace, 'all_fields', False),
        vertical=getattr(namespace, 'vertical', False),
        raw=getattr(namespace, 'raw', False),
        query=getattr(namespace, 'query', ''),
        location=list(getattr(namespace, 'location', None) or []),
        geo_id=list(getattr(namespace, 'geo_id', None) or []),
        limit=getattr(namespace, 'limit', DEFAULT_LIMIT),
        apply_link=getattr(namespace, 'apply_link', False),
        skip_promoted_jobs=getattr(namespace, 'skip_promoted_jobs', False),
        page_offset=getattr(namespace, 'page_offset', DEFAULT_PAGE_OFFSET),
        time=getattr(namespace, 'time', None),
        company_jobs_url=getattr(namespace, 'company_jobs_url', None),
        company_id=getattr(namespace, 'company_id', None),
        type=list(getattr(namespace, 'type', None) or []),
        experience=list(getattr(namespace, 'experience', None) or []),
        workplace=list(getattr(namespace, 'workplace', None) or []),
        easy_apply=getattr(namespace, 'easy_apply', False),
        under_10_applicants=getattr(namespace, 'under_10_applicants', False),
        verified=getattr(namespace, 'verified', False),
        url_or_id=getattr(namespace, 'url_or_id', ''),
        sort=getattr(namespace, 'sort', DEFAULT_SORT),
        all_posts=getattr(namespace, 'all_posts', False),
        author_title=getattr(namespace, 'author_title', None),
        author_company_id=list(getattr(namespace, 'author_company_id', None) or []),
    )


def parse_args(argv: list[str] | None = None) -> CliConfig:
    """Parse argv into a typed CliConfig."""
    parser = build_parser()
    namespace = parser.parse_args(argv)
    return _namespace_to_config(namespace)
