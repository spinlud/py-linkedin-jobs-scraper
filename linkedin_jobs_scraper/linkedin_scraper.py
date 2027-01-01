import asyncio
import json
import traceback
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from enum import Enum
from inspect import isawaitable, signature
from typing import TypeAlias, TypedDict
from urllib.parse import urlencode, urlparse

from .config import Config
from .events import Events, EventSession
from .exceptions import (
    CallbackException,
    ChromeNotFoundError,
    InvalidCookieException,
    LocationResolutionError,
    PageStructureError,
    ProxyAuthenticationError,
    UnresolvedLocationError,
)
from .filters import EMPLOYMENT_TYPE_FACET, EXPERIENCE_FACET, WORKPLACE_FACET, TimeFilters
from .login import ensure_session
from .query import Location, PostQuery, Query, QueryFilters, QueryOptions
from .strategies import AuthenticatedStrategy, PostsStrategy
from .utils.browser import BrowserOptions, Page, navigate, open_browser
from .utils.browser_errors import BROWSER_ERRORS
from .utils.constants import CONTENT_SEARCH_RESULTS_URL, HOME_URL, JOBS_SEARCH_RESULTS_URL
from .utils.event_loop import require_no_running_loop
from .utils.location_picker import is_worldwide
from .utils.logger import debug, error, info, warn
from .utils.pacing import MIN_SLOW_MO, PACING_CEILING_FACTOR, PACING_CEILING_LIMIT, Pacer
from .utils.session import get_session_cookie, is_on_linkedin, wait_for_linkedin
from .utils.session_source import (
    SessionSource,
    has_cookie_credentials,
    is_empty_dir,
    missing_session_message,
    resolve_session_source,
)
from .utils.url import get_job_id, get_query_params

# The arity depends on the event, and is checked when a callback is registered. A callback
# that returns an awaitable, a coroutine function among them, is awaited.
Callback: TypeAlias = Callable[..., object]  # type: ignore[explicit-any]  # no one signature

# Values of the Content search's datePosted parameter, which ANY leaves out
POST_TIME_VALUES = {
    TimeFilters.DAY: 'past-24h',
    TimeFilters.WEEK: 'past-week',
    TimeFilters.MONTH: 'past-month',
}


class Listener(TypedDict):
    cb: Callback
    once: bool


class LinkedinScraper:
    """
    The queries of a run are scraped one after another, each in a browser of its own. run(),
    scrape_posts() and scrape_job() block until they are done; run_async(), scrape_posts_async()
    and scrape_job_async() are the same work, for callers already inside an event loop. A callback
    may be a plain function or a coroutine function; the run waits for it either way, so a slow
    callback slows the run.

    Args:
        headless (bool): Run Chrome without a window.
        slow_mo (float): Seconds slept between jobs, to avoid 429 (Too many requests) errors. It is the
            floor on that sleep, so the fastest the run will ever go rather than the pace it keeps:
            unless adaptive_slow_mo is off, a run that gets throttled paces itself above this number
            and eases back down towards it. Must be at least 0.2, the fastest any run is allowed to
            ask for.
        adaptive_slow_mo (bool): Let the run find its own pace between slow_mo and
            min(10, slow_mo * 10), doubling it on every 429 LinkedIn answers and easing it back after
            a run of jobs nobody refused. Off makes slow_mo a fixed delay again.
        page_load_timeout (float): Seconds a navigation may take to get a response.
        chrome_user_data_dir (str): Path to a Chrome profile directory kept across runs; ~ is expanded. The
            session it holds takes precedence over LI_AT_COOKIE, which makes the scraper survive a revoked cookie
            without any manual step. Only one live browser can use a profile at a time. When it is None, the
            session comes from the cookies in the
            environment (LI_RM_COOKIE with LI_BCOOKIE, or LI_AT_COOKIE), or, when there are none, from the default
            profile ~/.lijs/chrome-profile (linkedin_jobs_scraper.login.sign_in creates it). A profile that is
            missing, empty or without a usable session makes the run emit INVALID_SESSION and raise
            InvalidCookieException; a missing or empty one does so before any browser opens.
        interactive_login (bool): Sign in by hand into the Chrome profile when it carries no reusable session,
            before the scrape starts. Requires the run to use a profile, chrome_user_data_dir or the default one,
            a display and somebody to type a password: it opens a visible browser and waits for it, so it is off
            by default and must stay off wherever nobody is watching, a CI job or a server.
        chrome_path (str): The Chrome binary to drive; ~ is expanded. None drives the installed Google Chrome.
            A path that does not exist raises ChromeNotFoundError, and so does a run with no Chrome installed.
        chrome_args (list[str]): Chrome command line flags, passed after the package's own, which always stay:
            Chrome keeps the last value of a repeated flag, so one that repeats a default overrides it: a
            --disable-features replaces the package's whole list. Chrome runs sandboxed except as root on
            Linux; --no-sandbox turns the sandbox off where it cannot start.
            --user-data-dir, --headless, --user-agent, --proxy-server and --lang raise ValueError: use
            chrome_user_data_dir, headless and proxy instead; the User-Agent is masked by the package and
            Chrome is kept in English for its own and logged-out pages. So do --enable-automation, --disable-blink-features,
            --password-store, --remote-debugging-port, --remote-debugging-address and
            --remote-debugging-pipe, which would show the browser is automated or lock the profile's
            cookies away. A flag is refused after one dash or two and in any case.
        proxy (str): One proxy for the whole scraper, as a URL such as http://user:pass@host:8080, with the
            credentials percent-encoded. A SOCKS proxy cannot carry credentials. The credentials are never
            logged; a proxy that refuses them raises ProxyAuthenticationError.
    """

    def __init__(
        self,
        headless: bool = True,
        slow_mo: float = 0.8,
        adaptive_slow_mo: bool = True,
        page_load_timeout: float = 20,
        chrome_user_data_dir: str | None = None,
        interactive_login: bool = False,
        chrome_path: str | None = None,
        chrome_args: list[str] | None = None,
        proxy: str | None = None,
    ):

        # Input validation
        if (
            not isinstance(slow_mo, int) and not isinstance(slow_mo, float)
        ) or slow_mo < MIN_SLOW_MO:
            raise ValueError(
                f'Input parameter slow_mo must be a number of seconds no smaller than '
                f'{MIN_SLOW_MO}: LinkedIn answers a run that asks for pages faster than '
                f'that with HTTP 429, and no pacing can make up for it'
            )

        if not isinstance(headless, bool):
            raise ValueError('Input parameter headless must be of type bool')

        if not isinstance(adaptive_slow_mo, bool):
            raise ValueError('Input parameter adaptive_slow_mo must be of type bool')

        if chrome_user_data_dir is not None and not isinstance(chrome_user_data_dir, str):
            raise ValueError('Input parameter chrome_user_data_dir must be of type str')

        if not isinstance(interactive_login, bool):
            raise ValueError('Input parameter interactive_login must be of type bool')

        browser_options = BrowserOptions.create(chrome_path, chrome_args, proxy)

        session_source = resolve_session_source(chrome_user_data_dir)

        if interactive_login and not session_source.is_persistent_profile:
            raise ValueError(
                'Input parameter interactive_login requires a Chrome profile, chrome_user_data_dir or '
                'the default one used when no cookie is set in the environment: signing in is only '
                'worth doing into a profile that outlives the run'
            )

        self.headless = headless
        self.slow_mo = slow_mo
        self.adaptive_slow_mo = adaptive_slow_mo
        self.page_load_timeout = page_load_timeout
        self.session_source: SessionSource = session_source
        self.chrome_user_data_dir: str | None = (
            str(session_source.chrome_user_data_dir)
            if session_source.chrome_user_data_dir is not None
            else None
        )
        self.interactive_login = interactive_login
        self.browser_options = browser_options

        # One pacer for the whole scraper, not one per query: LinkedIn enforces its limit per
        # account, so a refusal one query meets is a reason for the next to start slower. It
        # stays at slow_mo when the caller opted out of adapting.
        self.pacer = Pacer(
            floor=slow_mo,
            ceiling=min(PACING_CEILING_LIMIT, slow_mo * PACING_CEILING_FACTOR)
            if adaptive_slow_mo
            else slow_mo,
        )

        self._emitter: dict[Events, list[Listener]] = {
            Events.DATA: [],
            Events.POST_DATA: [],
            Events.ERROR: [],
            Events.METRICS: [],
            Events.BEGIN: [],
            Events.INVALID_SESSION: [],
            Events.SESSION_REFRESHED: [],
            Events.NOT_FOUND: [],
            Events.END: [],
        }

        # Every run authenticates, so there is one strategy and it is built unconditionally.
        # Whether the chosen source actually holds a session is only known once a browser is
        # open, which is where AuthenticatedStrategy._authenticate says what is missing.
        self._strategy = AuthenticatedStrategy(self, self._emit)
        self._posts_strategy = PostsStrategy(self._strategy)

    @staticmethod
    def _workplace_hint(location: str) -> str:
        """
        A pointer to the workplace filter for 'Remote', which LinkedIn's location picker
        does not know because remote work is a workplace type, not a place.
        """
        if location.strip().lower() != 'remote':
            return ''
        return (
            '; remote work is a workplace type, not a place: use the filter '
            'OnSiteOrRemoteFilters.REMOTE (--workplace remote in the CLI)'
        )

    @staticmethod
    def _geo_id(location: str | Location) -> str | None:
        """
        The geoId a location stands for: a Location's own, a numeric string as is, and None
        for no location, which leaves the location the account remembers applied. LinkedIn
        drops a free-text location= parameter, so a name it cannot be turned into a geoId
        is refused rather than searched without one.
        """
        if isinstance(location, Location):
            return location.geo_id

        name = location.strip()
        if name == '':
            return None
        if name.isdigit():
            return name

        raise UnresolvedLocationError(f'Location {name!r} is not a LinkedIn geoId')

    @staticmethod
    def _f_sal(filters: QueryFilters) -> str:
        """
        The f_SAL parameter: one section per facet with a selection, values comma-separated
        within a section and sections joined with '$' (workplace, experience, employment type)
        """
        sections: list[tuple[str, Sequence[Enum]]] = [
            (WORKPLACE_FACET, filters.on_site_or_remote),
            (EXPERIENCE_FACET, filters.experience),
            (EMPLOYMENT_TYPE_FACET, filters.type),
        ]
        return '$'.join(
            f'f_SA_id_{facet}:' + ','.join(e.value for e in values)
            for facet, values in sections
            if len(values) > 0
        )

    @staticmethod
    def _build_search_url(query: Query, location: str | Location = '') -> str:
        """
        Build jobs search url from query and location
        :param query: Query
        :param location: str | Location
        :return: str
        """

        if isinstance(location, Location):
            location_tag = location.label
        else:
            location_tag = location

        tag = f'[{query.query}][{location_tag}]'
        parsed = urlparse(JOBS_SEARCH_RESULTS_URL)
        params = {}

        if len(query.query) > 0:
            params['keywords'] = query.query

        geo_id = LinkedinScraper._geo_id(location)
        if geo_id is not None:
            params['geoId'] = geo_id

        filters = query.options.filters
        if filters is not None:
            if filters.company_jobs_url is not None:
                _params = get_query_params(filters.company_jobs_url)
                if 'f_C' in _params:
                    params['f_C'] = _params['f_C']
                    debug(tag, 'Applied company filter', filters.company_jobs_url)

            if filters.company_id is not None:
                params['f_C'] = filters.company_id
                debug(tag, 'Applied company filter', filters.company_id)

            if filters.time is not None:
                params['f_TPR'] = filters.time.value
                debug(tag, 'Applied time filter', filters.time)

            f_sal = LinkedinScraper._f_sal(filters)
            if f_sal:
                params['f_SAL'] = f_sal
                debug(tag, 'Applied f_SAL filters', f_sal)

            if filters.easy_apply:
                params['f_AL'] = 'true'
                debug(tag, 'Applied easy apply filter')

            if filters.under_10_applicants:
                params['f_EA'] = 'true'
                debug(tag, 'Applied under 10 applicants filter')

            if filters.verified:
                params['f_VJ'] = 'true'
                debug(tag, 'Applied verified filter')

        # Start offset
        params['start'] = '0'

        parsed = parsed._replace(query=urlencode(params))
        return parsed.geturl()

    @staticmethod
    def _build_posts_url(query: PostQuery) -> str:
        """
        Build content search url from a post query
        :param query: PostQuery
        :return: str
        """

        tag = f'[{query.query}]'
        filters = query.filters
        params: dict[str, str] = {}

        # LinkedIn takes a list as compact JSON, and the author's title as plain text
        if filters.job_posts_only:
            params['contentType'] = '["jobs"]'

        if filters.sort_by.value:
            params['sortBy'] = f'["{filters.sort_by.value}"]'

        if filters.time in POST_TIME_VALUES:
            params['datePosted'] = POST_TIME_VALUES[filters.time]

        if filters.author_title is not None:
            params['authorJobTitle'] = filters.author_title

        if filters.author_company_id:
            params['authorCompany'] = json.dumps(filters.author_company_id, separators=(',', ':'))

        if params:
            params['origin'] = 'FACETED_SEARCH'
            debug(tag, 'Applied post filters', params)

        params = {'keywords': query.query, **params}
        return urlparse(CONTENT_SEARCH_RESULTS_URL)._replace(query=urlencode(params)).geturl()

    async def _emit_refreshed_session(self, page: Page) -> None:
        """
        Report the session cookie when it no longer matches the one supplied

        :param page: Page
        :return: None
        """

        # The cookies are read as the document on screen would be sent them, so a run that
        # ended on an error page reports no session at all - which is exactly the run whose
        # caller most needs the session that was issued along the way
        if not await is_on_linkedin(page):
            try:
                await navigate(page, HOME_URL)
            except BROWSER_ERRORS:
                return

            if not await wait_for_linkedin(page):
                return

        li_at = await get_session_cookie(page)

        if li_at and li_at != Config.LI_AT_COOKIE:
            await self._emit(Events.SESSION_REFRESHED, EventSession(li_at=li_at))

    async def _prepare_session(self) -> None:
        """
        Report the session source and make sure it can be used, before any browser opens

        Chrome locks a profile directory, so an interactive sign in has to be over before a
        browser opens on it. A profile that is missing or empty holds no session, and with no
        cookie in the environment to seed it there is nothing to authenticate with: the run
        stops here, the way a profile without a usable session stops once a browser has
        looked at it - INVALID_SESSION, then InvalidCookieException - rather than have Chrome
        create an empty profile and fail later and less clearly. The profile is never created
        here.

        :return: None
        """

        info(self.session_source.describe())

        if self.interactive_login and not await ensure_session(
            self.chrome_user_data_dir, self.browser_options
        ):
            raise RuntimeError(
                'Interactive login did not establish a session, nothing to scrape with'
            )

        profile = self.session_source.chrome_user_data_dir
        if (
            self.session_source.is_persistent_profile
            and profile is not None
            and not has_cookie_credentials()
            and (not profile.is_dir() or is_empty_dir(profile))
        ):
            await self._emit(Events.INVALID_SESSION)
            raise InvalidCookieException(missing_session_message(profile))

    @asynccontextmanager
    async def _browser(self) -> AsyncIterator[Page]:
        """
        Open a browser, and close it however its use ends
        :return: the browser's page
        """

        async with open_browser(
            headless=self.headless,
            chrome_user_data_dir=self.chrome_user_data_dir,
            timeout=self.page_load_timeout,
            options=self.browser_options,
        ) as page:
            yield page

    @asynccontextmanager
    async def _failures_reported(self, tag: str) -> AsyncIterator[None]:
        """
        Turn a failure into an ERROR event, except for those meant for the caller
        :param tag: str
        :return: None
        """

        try:
            yield
        except ChromeNotFoundError:
            # Every query would fail the same way, and its message says what to do: no log with a
            # traceback, no ERROR event
            raise
        except (
            CallbackException,
            InvalidCookieException,
            PageStructureError,
            ProxyAuthenticationError,
        ) as e:
            error(tag, e)
            raise
        # ruff: ignore[BLE001] whatever else a query or a single job fails on is an ERROR event
        except Exception as e:
            error(tag, e)
            await self._emit(Events.ERROR, str(e) + '\n' + traceback.format_exc())

    async def _run(self, query: Query) -> None:
        """
        Run a query in a browser of its own, one location after another
        :param query: Query
        :return: None
        """

        tag = f'[{query.query}]'

        info('Starting new query', str(query))

        async with self._failures_reported(tag), self._browser() as page:
            # One browser serves every location of the query: each new browser means
            # another session establishment for LinkedIn to look at
            locations, page_offset = query.options.locations, query.options.page_offset
            # Query.merge_options gives them a value
            assert locations is not None
            assert page_offset is not None
            for location in locations:
                # A location entry is a plain string or a Location; the strategy and
                # EventData.location always receive the string label.
                location_label = location.label if isinstance(location, Location) else location
                tag = f'[{query.query}][{location_label}]'
                if isinstance(location, str) and is_worldwide(location):
                    warn(
                        tag,
                        f"Location {location!r} skipped: LinkedIn's search no longer offers a "
                        "worldwide search; omit the location to use the account's current location",
                    )
                    continue
                # The name LinkedIn should show as applied, known only for a name the picker resolved
                expected_location = ''
                try:
                    search_url = LinkedinScraper._build_search_url(query, location)
                except UnresolvedLocationError:
                    assert isinstance(location, str)  # a Location carries its geoId
                    # A name is turned into a geoId through the page's location picker
                    try:
                        picked = await self._strategy.resolve_location(page, tag, location)
                    except LocationResolutionError as e:
                        warn(tag, f'Could not resolve location {location!r}, skip', e)
                        continue
                    if picked is None:
                        warn(
                            tag,
                            f'Location {location!r} matches no LinkedIn location, skip'
                            + LinkedinScraper._workplace_hint(location),
                        )
                        continue
                    search_url = LinkedinScraper._build_search_url(
                        query, Location(geo_id=picked.geo_id, name=location)
                    )
                    expected_location = picked.label

                # Run strategy
                await self._strategy.run(
                    page,
                    search_url,
                    query,
                    location_label,
                    page_offset,
                    expected_location,
                )

            await self._emit_refreshed_session(page)

        # Emit END event
        await self._emit(Events.END)

    async def _run_posts(self, query: PostQuery) -> None:
        """
        Run a search of posts in a browser of its own
        :param query: PostQuery
        :return: None
        """

        info('Starting new posts query', str(query))

        async with self._failures_reported(f'[{query.query}]'), self._browser() as page:
            await self._posts_strategy.run(page, LinkedinScraper._build_posts_url(query), query)
            await self._emit_refreshed_session(page)

        # Emit END event
        await self._emit(Events.END)

    async def scrape_job_async(self, url_or_id: str, apply_link: bool = False) -> None:
        """
        Scrape a single job by its url or id, bypassing search and pagination
        :param url_or_id: a numeric id, a '/jobs/view/<id>' url or a '?currentJobId=<id>' url
        :param apply_link: bool
        :return: None
        :raises ChromeNotFoundError: when the Chrome to drive is not installed
        """

        job_id = get_job_id(url_or_id)
        tag = f'[job:{job_id}]'

        info('Starting single job scrape', job_id)

        await self._prepare_session()

        self._strategy.start_run()

        async with self._failures_reported(tag), self._browser() as page:
            await self._strategy.scrape_job(page, job_id, apply_link)
            await self._emit_refreshed_session(page)

    def scrape_job(self, url_or_id: str, apply_link: bool = False) -> None:
        """
        Scrape a single job by its url or id, blocking until it is done
        :param url_or_id: a numeric id, a '/jobs/view/<id>' url or a '?currentJobId=<id>' url
        :param apply_link: bool
        :return: None
        :raises RuntimeError: when called inside a running event loop
        :raises ChromeNotFoundError: when the Chrome to drive is not installed
        """

        require_no_running_loop('scrape_job', 'scrape_job_async')
        asyncio.run(self.scrape_job_async(url_or_id, apply_link))

    async def run_async(
        self, queries: Query | list[Query], options: QueryOptions | None = None
    ) -> None:
        """
        Run a query or a list of queries, one after another
        :param queries: Query | list[Query]
        :param options: QueryOptions | None
        :return: None
        :raises PageStructureError: when LinkedIn's page no longer has the structure it reads
        :raises ChromeNotFoundError: when the Chrome to drive is not installed
        """

        # Validate input
        if queries is None:
            raise ValueError('Parameter queries is missing')

        if not isinstance(queries, list):
            queries = [queries]

        for query in queries:
            if not isinstance(query, Query):
                raise ValueError(
                    f'A query object must be an instance of class Query, found {type(query)}'
                )
            query.validate()

        if options is not None:
            if not isinstance(options, QueryOptions):
                raise ValueError(
                    f'Parameter options must be an instance of class QueryOptions, found {type(options)}'
                )
            options.validate()

        # Merge with global options
        global_options = options if options is not None else QueryOptions()

        for query in queries:
            query.merge_options(global_options)

        await self._prepare_session()

        self._strategy.start_run()

        for query in queries:
            await self._run(query)

    def run(self, queries: Query | list[Query], options: QueryOptions | None = None) -> None:
        """
        Run a query or a list of queries, blocking until they are done
        :param queries: Query | list[Query]
        :param options: QueryOptions | None
        :return: None
        :raises RuntimeError: when called inside a running event loop
        :raises PageStructureError: when LinkedIn's page no longer has the structure it reads
        :raises ChromeNotFoundError: when the Chrome to drive is not installed
        """

        require_no_running_loop('run', 'run_async')
        asyncio.run(self.run_async(queries, options))

    async def scrape_posts_async(self, queries: PostQuery | list[PostQuery]) -> None:
        """
        Search LinkedIn's posts with a query or a list of queries, one after another
        :param queries: PostQuery | list[PostQuery]
        :return: None
        :raises PageStructureError: when LinkedIn's page no longer has the structure it reads
        :raises ChromeNotFoundError: when the Chrome to drive is not installed
        """

        # Validate input
        if queries is None:
            raise ValueError('Parameter queries is missing')

        if not isinstance(queries, list):
            queries = [queries]

        for query in queries:
            if not isinstance(query, PostQuery):
                raise ValueError(
                    f'A query object must be an instance of class PostQuery, found {type(query)}'
                )
            query.validate()

        await self._prepare_session()

        self._strategy.start_run()

        for query in queries:
            await self._run_posts(query)

    def scrape_posts(self, queries: PostQuery | list[PostQuery]) -> None:
        """
        Search LinkedIn's posts with a query or a list of queries, blocking until they are done
        :param queries: PostQuery | list[PostQuery]
        :return: None
        :raises RuntimeError: when called inside a running event loop
        :raises PageStructureError: when LinkedIn's page no longer has the structure it reads
        :raises ChromeNotFoundError: when the Chrome to drive is not installed
        """

        require_no_running_loop('scrape_posts', 'scrape_posts_async')
        asyncio.run(self.scrape_posts_async(queries))

    def on(self, event: Events, cb: Callback, once: bool = False) -> None:
        """
        Add callback for the given event
        :param event: Events
        :param cb: Callback
        :param once: bool
        :return: None
        """

        if not isinstance(event, Events):
            raise ValueError('Event must be an instance of enum class Events')

        if not callable(cb):
            raise ValueError('Callback must be callable')

        if event in (
            Events.DATA,
            Events.POST_DATA,
            Events.ERROR,
            Events.METRICS,
            Events.SESSION_REFRESHED,
            Events.BEGIN,
            Events.NOT_FOUND,
        ):
            allowed_params = 1
        else:
            allowed_params = 0

        try:
            signature(cb).bind(*([None] * allowed_params))
        except TypeError as e:
            raise ValueError(
                f'Callback for event {event} must accept {allowed_params} argument(s): {e}'
            ) from e

        self._emitter[event].append({'cb': cb, 'once': once})

    def once(self, event: Events, cb: Callback) -> None:
        """
        Add once callback for the given event
        :param event: Events
        :param cb: Callback
        :return: None
        """

        self.on(event, cb, once=True)

    async def _emit(self, event: Events, *args: object) -> None:
        """
        Run the callbacks for the given event, awaiting those that return an awaitable
        :param event: Events
        :param args: object
        :return: None
        """

        # The callbacks registered when the event happened, less those a callback removes; a
        # 'once' callback is removed before it runs, so it never runs twice
        for listener in list(self._emitter[event]):
            if not any(e is listener for e in self._emitter[event]):
                continue
            if listener['once']:
                self._emitter[event] = [e for e in self._emitter[event] if e is not listener]
            try:
                result = listener['cb'](*args)
                if isawaitable(result):
                    await result
            except Exception as e:
                # Whatever a callback raises is the caller's own failure
                raise CallbackException(str(e) + '\n' + traceback.format_exc()) from e

    def remove_listener(self, event: Events, cb: Callback) -> bool:
        """
        Remove listener for the given event
        :param event: Events
        :param cb: Callback
        :return:
        """

        if not isinstance(event, Events):
            raise ValueError('Event must be an instance of enum class Events')

        n = len(self._emitter[event])
        self._emitter[event] = [e for e in self._emitter[event] if e['cb'] != cb]
        return len(self._emitter[event]) < n

    def remove_all_listeners(self, event: Events) -> None:
        """
        Remove all listeners for the given event
        :param event: Events
        :return: None
        """

        if not isinstance(event, Events):
            raise ValueError('Event must be an instance of enum class Events')

        self._emitter[event] = []
