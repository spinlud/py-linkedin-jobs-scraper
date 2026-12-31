from typing import TypeVar
from urllib.parse import urlparse

from ..filters import (
    ExperienceLevelFilters,
    OnSiteOrRemoteFilters,
    PostSortFilters,
    TimeFilters,
    TypeFilters,
)
from ..utils.url import get_query_params

F = TypeVar('F')


class _Base:
    def __str__(self) -> str:
        params = [
            f'{k}={v!s}'
            for k, v in self.__dict__.items()
            if v is not None and not self._is_empty_list(v)
        ]
        return f'{self.__class__.__name__}({" ".join(params)})'

    @staticmethod
    def _is_empty_list(v: object) -> bool:
        return isinstance(v, list) and len(v) == 0


class Location(_Base):
    def __init__(self, geo_id: str, name: str | None = None):
        super().__init__()
        self.geo_id = geo_id
        self.name = name

    @property
    def label(self) -> str:
        return self.name or self.geo_id

    def validate(self) -> None:
        if not isinstance(self.geo_id, str) or len(self.geo_id) == 0:
            raise ValueError('Parameter geo_id must be a non-empty string')
        if self.name is not None and not isinstance(self.name, str):
            raise ValueError('Parameter name must be a string')


class QueryFilters(_Base):
    @staticmethod
    def process_filter(filter: F | list[F] | None) -> list[F]:
        if filter is not None:
            if not isinstance(filter, list):
                return [filter]
            return filter
        return []

    def __init__(
        self,
        company_jobs_url: str | None = None,
        company_id: str | None = None,
        time: TimeFilters | None = None,
        type: TypeFilters | list[TypeFilters] | None = None,
        experience: ExperienceLevelFilters | list[ExperienceLevelFilters] | None = None,
        on_site_or_remote: OnSiteOrRemoteFilters | list[OnSiteOrRemoteFilters] | None = None,
        easy_apply: bool = False,
        under_10_applicants: bool = False,
        verified: bool = False,
    ):

        super().__init__()

        self.company_jobs_url = company_jobs_url
        self.company_id = company_id
        self.time = time
        self.type = self.process_filter(type)
        self.experience = self.process_filter(experience)
        self.on_site_or_remote = self.process_filter(on_site_or_remote)
        self.easy_apply = easy_apply
        self.under_10_applicants = under_10_applicants
        self.verified = verified

    def _validate_company(self) -> None:
        if self.company_jobs_url is not None:
            if not isinstance(self.company_jobs_url, str):
                raise ValueError('Parameter company_jobs_url must be a string')

            try:
                url = urlparse(self.company_jobs_url)
            except ValueError as e:
                raise ValueError('Parameter company_jobs_url must be a valid url') from e

            if 'f_C' not in get_query_params(self.company_jobs_url):
                if not url.scheme or not url.netloc:
                    raise ValueError('Parameter company_jobs_url must be a valid url')
                raise ValueError(
                    'Parameter company_jobs_url is invalid. '
                    'Please check the documentation on how find a company jobs link from LinkedIn'
                )

        if self.company_id is not None:
            if not isinstance(self.company_id, str) or not self.company_id.isdigit():
                raise ValueError('Parameter company_id must be a numeric string')
            if self.company_jobs_url is not None:
                raise ValueError(
                    'Parameters company_id and company_jobs_url are mutually exclusive'
                )

    def validate(self) -> None:
        self._validate_company()

        if self.time is not None and not isinstance(self.time, TimeFilters):
            raise ValueError('Parameter time must be of type TimeFilters')

        if any(not isinstance(e, TypeFilters) for e in self.type):
            raise ValueError('Parameter type must be of type Union[TypeFilters, List[TypeFilters]]')

        if any(not isinstance(e, ExperienceLevelFilters) for e in self.experience):
            raise ValueError(
                'Parameter experience must be of type '
                'Union[ExperienceLevelFilters, List[ExperienceLevelFilters]]'
            )

        if any(not isinstance(e, OnSiteOrRemoteFilters) for e in self.on_site_or_remote):
            raise ValueError(
                'Parameter on_site_or_remote must be of type '
                'Union[OnSiteOrRemoteFilters, List[OnSiteOrRemoteFilters]]'
            )

        if not isinstance(self.easy_apply, bool):
            raise ValueError('Parameter easy_apply must be a boolean')

        if not isinstance(self.under_10_applicants, bool):
            raise ValueError('Parameter under_10_applicants must be a boolean')

        if not isinstance(self.verified, bool):
            raise ValueError('Parameter verified must be a boolean')


class QueryOptions(_Base):
    def __init__(
        self,
        limit: int | None = None,
        locations: str | Location | list[str | Location] | None = None,
        filters: QueryFilters | None = None,
        apply_link: bool | None = None,
        skip_promoted_jobs: bool | None = None,
        page_offset: int | None = None,
    ):

        super().__init__()

        if isinstance(locations, (str, Location)):
            locations = [locations]

        self.limit = limit
        self.locations = locations
        self.filters = filters
        self.apply_link = apply_link
        self.skip_promoted_jobs = skip_promoted_jobs
        self.page_offset = page_offset

    def validate(self) -> None:
        if self.limit is not None and (not isinstance(self.limit, int) or self.limit < 0):
            raise ValueError('Parameter limit must be a positive integer')

        if self.locations is not None:
            if not isinstance(self.locations, list) or any(
                not isinstance(e, (str, Location)) for e in self.locations
            ):
                raise ValueError(
                    'Parameter locations must be a list of strings or Location objects'
                )
            for e in self.locations:
                if isinstance(e, Location):
                    e.validate()

        if self.apply_link is not None and not isinstance(self.apply_link, bool):
            raise ValueError('Parameter apply_link must be a boolean')

        if self.skip_promoted_jobs is not None and not isinstance(self.skip_promoted_jobs, bool):
            raise ValueError('Parameter skip_promoted_jobs must be a boolean')

        if self.page_offset is not None and (
            not isinstance(self.page_offset, int) or self.page_offset < 0
        ):
            raise ValueError('Parameter page_offset must be a positive integer')

        if self.filters is not None:
            self.filters.validate()


class Query(_Base):
    def __init__(self, query: str = '', options: QueryOptions | None = None):
        super().__init__()

        self.query = query
        self.options = options if options is not None else QueryOptions()

    def merge_options(self, options: QueryOptions) -> None:
        if self.options.limit is None:
            self.options.limit = options.limit if options.limit is not None else 25

        if self.options.apply_link is None:
            self.options.apply_link = (
                options.apply_link if options.apply_link is not None else False
            )

        if self.options.skip_promoted_jobs is None:
            self.options.skip_promoted_jobs = (
                options.skip_promoted_jobs if options.skip_promoted_jobs is not None else False
            )

        if self.options.page_offset is None:
            self.options.page_offset = options.page_offset if options.page_offset is not None else 0

        if self.options.locations is None:
            # An empty location searches the account's current location
            self.options.locations = options.locations if options.locations is not None else ['']

        if self.options.filters is None and options.filters is not None:
            self.options.filters = options.filters

    def validate(self) -> None:
        if not isinstance(self.query, str):
            raise ValueError('Parameter query must be a string')

        # LinkedIn's jobs search page answers a search without keywords with a landing page of
        # suggested searches, never with results
        if len(self.query.strip()) == 0:
            raise ValueError(
                'Parameter query must hold search keywords: LinkedIn shows no '
                'results for a search without them'
            )

        self.options.validate()


class PostQueryFilters(_Base):
    def __init__(
        self,
        time: TimeFilters | None = None,
        sort_by: PostSortFilters = PostSortFilters.LATEST,
        job_posts_only: bool = True,
        author_title: str | None = None,
        author_company_id: str | list[str] | None = None,
    ):

        super().__init__()

        self.time = time
        self.sort_by = sort_by
        self.job_posts_only = job_posts_only
        self.author_title = author_title
        self.author_company_id = QueryFilters.process_filter(author_company_id)

    def validate(self) -> None:
        if self.time is not None and not isinstance(self.time, TimeFilters):
            raise ValueError('Parameter time must be of type TimeFilters')

        if not isinstance(self.sort_by, PostSortFilters):
            raise ValueError('Parameter sort_by must be of type PostSortFilters')

        if not isinstance(self.job_posts_only, bool):
            raise ValueError('Parameter job_posts_only must be a boolean')

        if self.author_title is not None and (
            not isinstance(self.author_title, str) or len(self.author_title.strip()) == 0
        ):
            raise ValueError('Parameter author_title must be a non-empty string')

        if any(
            not isinstance(e, str) or not e.isascii() or not e.isdigit()
            for e in self.author_company_id
        ):
            raise ValueError(
                'Parameter author_company_id must be a numeric string or a list of numeric strings'
            )


class PostQuery(_Base):
    """A search of LinkedIn's posts. No filters means the default ones, not an unfiltered search."""

    def __init__(self, query: str, limit: int = 25, filters: PostQueryFilters | None = None):
        super().__init__()

        self.query = query
        self.limit = limit
        self.filters = filters if filters is not None else PostQueryFilters()

    def validate(self) -> None:
        if not isinstance(self.query, str) or len(self.query.strip()) == 0:
            raise ValueError('Parameter query must be a string holding search keywords')

        # Python counts true and false among the integers
        if not isinstance(self.limit, int) or isinstance(self.limit, bool) or self.limit < 0:
            raise ValueError('Parameter limit must be a positive integer')

        if not isinstance(self.filters, PostQueryFilters):
            raise ValueError('Parameter filters must be of type PostQueryFilters')

        self.filters.validate()
