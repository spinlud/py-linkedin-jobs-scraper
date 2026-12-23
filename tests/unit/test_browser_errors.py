"""A browser that fails is tolerated where nothing depends on its answer. A bug in this package is
never mistaken for that."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from itertools import count
from pathlib import Path

import pytest
from patchright.async_api import TimeoutError as PlaywrightTimeoutError

from linkedin_jobs_scraper import login
from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventData, Events
from linkedin_jobs_scraper.exceptions import InvalidCookieException, ProxyAuthenticationError
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils import browser
from linkedin_jobs_scraper.utils.browser import DISABLE_FEATURES, Error, navigate, open_browser

from .test_interrupts import (
    JOB_ID,
    ApplyButtonBrowser,
    Calls,
    EmptyJarBrowser,
    Failure,
    LeftLinkedinBrowser,
    RememberedBrowser,
    ServerActionBrowser,
    SignedInBrowser,
    SignInPageBrowser,
    StillRenderingBrowser,
    TwoTabsBrowser,
    UnrenderedJobBrowser,
    install_browsers,
    install_playwright,
)
from .test_job_events import FakePage, install_fake_clock


def bug() -> Exception:
    return AttributeError('bug in the package')


def chrome_is_gone() -> Exception:
    return Error('Target page, context or browser has been closed')


def evaluation_times_out() -> Exception:
    return asyncio.TimeoutError()


BROWSER_FAILURES = [chrome_is_gone, evaluation_times_out]


@pytest.fixture(autouse=True)
def _no_waiting_and_one_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(Config, 'LI_RM_COOKIE', None)
    monkeypatch.setattr(Config, 'LI_BCOOKIE', None)
    install_fake_clock(monkeypatch)
    monkeypatch.setattr(authenticated_strategy, 'SINGLE_JOB_PANEL_TIMEOUT', 0.2)


def _outcomes(
    monkeypatch: pytest.MonkeyPatch,
    browser_type: type[SignedInBrowser],
    failure: Failure,
    action: Callable[[], str],
) -> list[tuple[str, str]]:
    """Run the action once per browser call it makes, failing that call. List the failed call and
    what came of the action: what it returned, or 'raised'."""
    outcomes: list[tuple[str, str]] = []
    for at in count(1):
        calls = Calls(at, failure)
        install_browsers(monkeypatch, browser_type, calls)
        try:
            outcome = action()
        except type(failure()):
            outcome = 'raised'
        if calls.failed is None:
            assert at > 1, 'the action never called the browser'
            break
        outcomes.append((calls.failed, outcome))
    return outcomes


def _outcome(scrape: Callable[[LinkedinScraper], None]) -> str:
    errors: list[str] = []
    scraper = LinkedinScraper()
    scraper.on(Events.ERROR, errors.append)
    try:
        scrape(scraper)
    except InvalidCookieException:
        return 'no session'
    return 'ERROR' if errors else 'no ERROR'


def _scrape_job() -> str:
    return _outcome(lambda scraper: scraper.scrape_job(JOB_ID, apply_link=True))


def _search() -> str:
    options = QueryOptions(locations=['103350119'], limit=1, apply_link=True)
    return _outcome(lambda scraper: scraper.run(Query(query='engineer', options=options)))


SINGLE_JOB_BROWSERS = [
    SignedInBrowser,
    ApplyButtonBrowser,
    ServerActionBrowser,
    StillRenderingBrowser,
    UnrenderedJobBrowser,
    RememberedBrowser,
    EmptyJarBrowser,
    LeftLinkedinBrowser,
]


@pytest.mark.parametrize('browser_type', SINGLE_JOB_BROWSERS)
def test_a_bug_at_any_browser_call_of_a_single_job_scrape_is_an_error_event(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser]
) -> None:
    outcomes = _outcomes(monkeypatch, browser_type, bug, _scrape_job)

    assert {outcome for _call, outcome in outcomes} == {'ERROR'}


@pytest.mark.parametrize(
    'browser_type', [SignedInBrowser, TwoTabsBrowser, ServerActionBrowser, EmptyJarBrowser]
)
def test_a_bug_at_any_browser_call_of_a_search_is_an_error_event(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser]
) -> None:
    outcomes = _outcomes(monkeypatch, browser_type, bug, _search)

    assert {outcome for _call, outcome in outcomes} == {'ERROR'}


@pytest.mark.parametrize('failure', BROWSER_FAILURES)
@pytest.mark.parametrize('browser_type', SINGLE_JOB_BROWSERS)
def test_a_failed_browser_probe_of_a_single_job_scrape_is_no_error_event(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser], failure: Failure
) -> None:
    outcomes = _outcomes(monkeypatch, browser_type, failure, _scrape_job)

    error_calls = {call for call, outcome in outcomes if outcome == 'ERROR'}
    assert error_calls == {'goto'}


@pytest.mark.parametrize('failure', BROWSER_FAILURES)
@pytest.mark.parametrize('browser_type', [TwoTabsBrowser, ServerActionBrowser])
def test_a_failed_browser_probe_of_a_search_is_no_error_event(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser], failure: Failure
) -> None:
    outcomes = _outcomes(monkeypatch, browser_type, failure, _search)

    error_calls = {call for call, outcome in outcomes if outcome == 'ERROR'}
    assert error_calls == {'goto', 'evaluate'}
    # Reading the card, and clicking it, and the applied location: no other page script
    script_outcomes = [outcome for call, outcome in outcomes if call == 'evaluate']
    assert script_outcomes.count('ERROR') <= 3


def test_a_browser_that_fails_to_close_is_no_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chromium = install_playwright(monkeypatch, close_failure=chrome_is_gone)
    delivered: list[EventData] = []
    errors: list[str] = []
    # A headed browser, so that no User-Agent probe is launched
    scraper = LinkedinScraper(headless=False)
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID)
    scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=1)))

    assert chromium.context.is_closing
    assert errors == []
    assert len(delivered) == 2


def test_a_browser_that_fails_to_close_without_a_message_is_no_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chromium = install_playwright(monkeypatch, close_failure=lambda: Error(''))
    errors: list[str] = []
    scraper = LinkedinScraper(headless=False)
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID)

    assert chromium.context.is_closing
    assert errors == []


@pytest.mark.parametrize('failure', BROWSER_FAILURES)
def test_a_browser_that_does_not_start_leaves_the_user_agent_unmasked(
    monkeypatch: pytest.MonkeyPatch, failure: Failure
) -> None:
    chromium = install_playwright(monkeypatch, launch_failure=failure)
    monkeypatch.setattr(browser, '_masked_user_agents', {})

    async def open_headless() -> None:
        async with open_browser(headless=True):
            pass

    asyncio.run(open_headless())

    assert chromium.args == [
        ['--lang=en-GB', '--window-size=1472,828', '--screen-info={1920x1080}', DISABLE_FEATURES]
    ]
    assert browser._masked_user_agents == {}


def test_an_apply_tab_that_never_leaves_about_blank_costs_the_apply_link_and_not_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BlankTabBrowser(SignedInBrowser):
        has_apply_button = True

        def click_apply(self) -> None:
            self.open_popup_on('about:blank')

    install_browsers(monkeypatch, BlankTabBrowser, Calls())
    delivered: list[EventData] = []
    errors: list[str] = []
    scraper = LinkedinScraper()
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID, apply_link=True)
    options = QueryOptions(locations=['103350119'], limit=1, apply_link=True)
    scraper.run(Query(query='engineer', options=options))

    assert errors == []
    assert [data.apply_link for data in delivered] == ['', '']


def test_a_type_error_while_looking_for_the_apply_link_is_an_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BuggyTab(SignedInBrowser):
        @property
        def url(self) -> str:
            raise TypeError('bug in the package')

        @url.setter
        def url(self, _url: str) -> None:
            pass

    class BuggyTabsBrowser(SignedInBrowser):
        has_apply_button = True

        def click_apply(self) -> None:
            tab = BuggyTab(self.calls)
            tab.context = self.context
            self.open_popup(tab)

    install_browsers(monkeypatch, BuggyTabsBrowser, Calls())
    delivered: list[EventData] = []
    errors: list[str] = []
    scraper = LinkedinScraper()
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID, apply_link=True)

    assert delivered == []
    assert len(errors) == 1
    assert 'bug in the package' in errors[0]


def test_a_bug_at_any_browser_call_of_a_login_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def sign_in() -> str:
        return str(login.sign_in(tmp_path / 'profile'))

    outcomes = _outcomes(monkeypatch, SignInPageBrowser, bug, sign_in)

    assert {outcome for _call, outcome in outcomes} == {'raised'}


def test_a_bug_at_any_browser_call_of_the_check_for_credentials_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def has_credentials() -> str:
        return str(asyncio.run(login.has_credentials(tmp_path)))

    outcomes = _outcomes(monkeypatch, SignedInBrowser, bug, has_credentials)

    assert {outcome for _call, outcome in outcomes} == {'raised'}


@pytest.mark.parametrize('failure', BROWSER_FAILURES)
def test_a_failed_browser_probe_of_a_sign_in_raises_only_at_goto(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Failure
) -> None:
    def sign_in() -> str:
        return str(login.sign_in(tmp_path / 'profile'))

    login_outcomes = _outcomes(monkeypatch, SignInPageBrowser, failure, sign_in)

    assert {call for call, outcome in login_outcomes if outcome == 'raised'} == {'goto'}


@pytest.mark.parametrize('failure', BROWSER_FAILURES)
def test_a_failed_browser_probe_of_the_check_for_credentials_never_reads_as_signed_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Failure
) -> None:
    def has_credentials() -> str:
        try:
            return str(asyncio.run(login.has_credentials(tmp_path)))
        except RuntimeError as e:
            return 'unchecked' if str(e) == login.CHECK_FAILED_MESSAGE else repr(e)

    check_outcomes = _outcomes(monkeypatch, SignedInBrowser, failure, has_credentials)

    assert {outcome for _call, outcome in check_outcomes} <= {'True', 'unchecked'}
    assert {call for call, outcome in check_outcomes if outcome == 'unchecked'} >= {
        'goto',
        'cookies',
    }


def test_a_page_state_of_an_unknown_shape_is_described_not_raised() -> None:
    class ListAnsweringPage(FakePage):
        def answer(self, script: str, arg: object) -> object:
            return ['not', 'a', 'page', 'state']

    description = asyncio.run(
        authenticated_strategy.AuthenticatedStrategy._describe_page(ListAnsweringPage())  # type: ignore[arg-type]  # a fake page
    )

    assert description == 'page state unreadable (page state: expected an object, found list)'


class FakeRequest:
    def is_navigation_request(self) -> bool:
        return True


class FakeResponse:
    def __init__(self, status: int, frame: object) -> None:
        self.status = status
        self.frame = frame
        self.request = FakeRequest()


class FailingNavigationPage:
    """A page whose every navigation fails with the given message, after the response with the
    given status, if any."""

    def __init__(
        self, message: str, failure: type[Error] = Error, status: int | None = None
    ) -> None:
        self.message = message
        self.failure = failure
        self.status = status
        self.main_frame = object()
        self.listeners: list[Callable[[FakeResponse], None]] = []

    def on(self, event: str, listener: Callable[[FakeResponse], None]) -> None:
        assert event == 'response'
        self.listeners.append(listener)

    def remove_listener(self, event: str, listener: Callable[[FakeResponse], None]) -> None:
        self.listeners.remove(listener)

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        if self.status is not None:
            for listener in self.listeners:
                listener(FakeResponse(self.status, self.main_frame))
        raise self.failure(self.message)


def test_navigate_raises_a_proxy_that_refuses_its_credentials() -> None:
    page = FailingNavigationPage(
        'Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at https://www.linkedin.com/feed/',
        status=407,
    )

    with pytest.raises(ProxyAuthenticationError, match='407'):
        asyncio.run(navigate(page, 'https://www.linkedin.com/feed/'))  # type: ignore[arg-type]  # a fake page

    assert page.listeners == []


def test_navigate_tolerates_a_refused_response_from_linkedin() -> None:
    page = FailingNavigationPage(
        'Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at https://www.linkedin.com/feed/',
        status=429,
    )

    asyncio.run(navigate(page, 'https://www.linkedin.com/feed/'))  # type: ignore[arg-type]  # a fake page


def test_navigate_tolerates_the_error_page_chrome_shows_for_a_failed_response() -> None:
    page = FailingNavigationPage(
        'Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at https://www.linkedin.com/feed/'
    )

    asyncio.run(navigate(page, 'https://www.linkedin.com/feed/'))  # type: ignore[arg-type]  # a fake page


@pytest.mark.parametrize(
    'message, failure',
    [
        ('Page.goto: Timeout 20000ms exceeded.', PlaywrightTimeoutError),
        ('Page.goto: net::ERR_ABORTED at https://www.linkedin.com/feed/', Error),
    ],
)
def test_navigate_raises_a_navigation_that_leaves_the_previous_page_on_screen(
    message: str, failure: type[Error]
) -> None:
    page = FailingNavigationPage(message, failure)

    with pytest.raises(failure):
        asyncio.run(navigate(page, 'https://www.linkedin.com/feed/'))  # type: ignore[arg-type]  # a fake page


def test_navigate_raises_a_browser_that_has_closed() -> None:
    page = FailingNavigationPage('Target page, context or browser has been closed')

    with pytest.raises(Error, match='has been closed'):
        asyncio.run(navigate(page, 'https://www.linkedin.com/feed/'))  # type: ignore[arg-type]  # a fake page
