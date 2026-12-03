"""Ctrl-C, whichever browser call or callback it lands in, reaches the caller, and the browser
closes on its way out."""

from __future__ import annotations

import asyncio
import gc
import json
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from urllib.parse import urlencode

import pytest

from linkedin_jobs_scraper import login
from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventData, Events
from linkedin_jobs_scraper.exceptions import CallbackException
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils import browser
from linkedin_jobs_scraper.utils.browser import open_browser
from linkedin_jobs_scraper.utils.constants import FEED_URL
from linkedin_jobs_scraper.utils.job_record import RawJobDetails
from tests.unit.test_job_events import (
    FakeContext,
    FakePage,
    FakeResponse,
    install_fake_clock,
    scraper_module,
)

JOB_ID = '4438239210'
APPLY_URL = 'https://example.com/apply'
NAVIGATION_URL = (
    'https://www.linkedin.com/flagship-web/rsc-action/actions/navigation'
    '?screenId=com.linkedin.sdui.flagshipnav.jobs.ShareYourProfileModal'
)


def navigation_body(target: str, open_in_new_tab: bool = True) -> str:
    """The answer to a server-action apply button, opening a /safety/go/ redirect to target."""
    url = 'https://www.linkedin.com/safety/go/?' + urlencode({'url': target, 'urlhash': 'AbCd'})
    action = {
        '$type': 'proto.sdui.actions.core.NavigateToUrl',
        'openInNewTab': open_in_new_tab,
        'urlValue': {'$case': 'url', 'url': url},
    }
    return '3:I["$1",[],"$2"]\n0:' + json.dumps([{'actions': [{'value': {'url': action}}]}])


Failure = Callable[[], BaseException]


class Calls:
    """Raises the failure on the browser call numbered `at`, counted over every browser it
    serves; 0 never raises."""

    def __init__(self, at: int = 0, failure: Failure = KeyboardInterrupt) -> None:
        self.at = at
        self.failure = failure
        self.calls = 0
        self.failed: str | None = None

    def count(self, name: str) -> None:
        self.calls += 1
        if self.calls == self.at:
            self.failed = name
            raise self.failure()


class SignedInContext(FakeContext):
    """The cookies of a browser whose every call is counted."""

    def __init__(self, calls: Calls, session: str | None = 'session-value') -> None:
        super().__init__(session)
        self.calls = calls

    async def cookies(self, urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        self.calls.count('cookies')
        return await super().cookies(urls)

    async def add_cookies(self, cookies: Sequence[dict[str, object]]) -> None:
        self.calls.count('add_cookies')
        await super().add_cookies(cookies)

    async def clear_cookies(self, name: str | None = None) -> None:
        self.calls.count('clear_cookies')
        await super().clear_cookies(name)


class SignedInBrowser(FakePage):
    """A browser signed in to LinkedIn and showing the page of one job."""

    job_state: str | None = 'details'
    session: str | None = 'session-value'

    def __init__(self, calls: Calls | None = None) -> None:
        super().__init__()
        self.calls = calls if calls is not None else Calls()
        self.context = self.make_context()
        self.context.tabs.append(self)
        # The url stays where it is, so that no page is ever taken for the sign in page
        self.url = 'https://www.linkedin.com/jobs/'
        self.opened: list[str] = []

    def make_context(self) -> SignedInContext:
        return SignedInContext(self.calls, self.session)

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        self.calls.count('goto')
        await super().goto(url, wait_until)

    def navigate(self, url: str) -> None:
        self.opened.append(url)

    async def evaluate(
        self, script: str, arg: object = None, isolated_context: bool | None = None
    ) -> object:
        self.calls.count('evaluate')
        return await super().evaluate(script, arg, isolated_context)

    async def close(self) -> None:
        self.calls.count('close')
        await super().close()

    def count_matches(self, selector: str) -> int:
        self.calls.count('count')
        return super().count_matches(selector)

    def click(self, selector: str, timeout: float | None) -> None:
        self.calls.count('click')
        super().click(selector, timeout)

    def press(self, key: str) -> None:
        self.calls.count('press')
        super().press(key)

    def answer(self, script: str, arg: object) -> object:
        if script == authenticated_strategy.SINGLE_JOB_STATE_SCRIPT:
            return self.job_state
        if 'document.title' in script:
            return None
        return super().answer(script, arg)

    def open_tab(self, url: str) -> SignedInBrowser:
        """A second tab of this browser, on the given url."""
        tab = SignedInBrowser(self.calls)
        tab.context = self.context
        tab.url = url
        self.context.tabs.append(tab)
        return tab

    def open_popup_on(self, url: str) -> SignedInBrowser:
        """A tab this page opens, on the given url."""
        popup = SignedInBrowser(self.calls)
        popup.context = self.context
        popup.url = url
        self.open_popup(popup)
        return popup


class ApplyButtonBrowser(SignedInBrowser):
    """The job's apply button opens its external site in a second tab."""

    has_apply_button = True

    def click_apply(self) -> None:
        self.open_popup_on(APPLY_URL)


class CountedResponse(FakeResponse):
    """A response whose body is read with a counted browser call."""

    def __init__(self, calls: Calls, url: str, body: str) -> None:
        super().__init__(url, body)
        self.calls = calls

    async def text(self) -> str:
        self.calls.count('text')
        return await super().text()


class ServerActionBrowser(SignedInBrowser):
    """The job's apply button asks LinkedIn where to go, and opens a modal instead of a tab."""

    has_apply_button = True

    def click_apply(self) -> None:
        self.respond(CountedResponse(self.calls, NAVIGATION_URL, navigation_body(APPLY_URL)))
        self.dialog_open = True


class TwoTabsBrowser(ApplyButtonBrowser):
    """A second tab is open beside the results from the start."""

    def __init__(self, calls: Calls | None = None) -> None:
        super().__init__(calls)
        self.open_tab(APPLY_URL)


class StillRenderingBrowser(SignedInBrowser):
    """The job's details are not rendered at the first reading."""

    readings = 0

    def read_details(self, job_id: str) -> RawJobDetails:
        self.readings += 1
        if self.readings == 1:
            raise browser.Error('Execution context was destroyed')
        return super().read_details(job_id)


class UnrenderedJobBrowser(SignedInBrowser):
    """The job's page never renders."""

    job_state = None


class RememberedContext(SignedInContext):
    """LinkedIn issues the session once an authenticated route is opened."""

    def __init__(self, calls: Calls, page: SignedInBrowser) -> None:
        super().__init__(calls, None)
        self.page = page

    async def cookies(self, urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        if FEED_URL in self.page.opened:
            self.cookie_jar.setdefault('li_at', 'session-value')
        return await super().cookies(urls)


class RememberedBrowser(SignedInBrowser):
    def make_context(self) -> SignedInContext:
        return RememberedContext(self.calls, self)


class EmptyJarBrowser(SignedInBrowser):
    """The session is the one the environment supplies."""

    session = None


class LeftLinkedinBrowser(SignedInBrowser):
    """The browser ends on an error page once the job has been read."""

    is_job_read = False

    def read_details(self, job_id: str) -> RawJobDetails:
        self.is_job_read = True
        return super().read_details(job_id)

    def answer(self, script: str, arg: object) -> object:
        if 'document.location.hostname' in script and self.is_job_read:
            return 'chromewebdata'
        return super().answer(script, arg)


class SignInPageContext(SignedInContext):
    """No session until the person at the browser signs in, at the third reading."""

    reads = 0

    async def cookies(self, urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        self.reads += 1
        cookies = await super().cookies(urls)
        return cookies if self.reads > 2 else []


class SignInPageBrowser(SignedInBrowser):
    """The profile holds no session until the person at the browser signs in."""

    form_reads = 0

    def make_context(self) -> SignedInContext:
        return SignInPageContext(self.calls, self.session)

    def answer(self, script: str, arg: object) -> object:
        if '!!document.querySelector' in script:
            self.form_reads += 1
            return self.form_reads == 1
        return super().answer(script, arg)


class Browsers:
    """An open_browser that hands out a new browser of the given type each time, and records how
    many it opened and how many it closed."""

    def __init__(self, browser_type: type[SignedInBrowser], calls: Calls) -> None:
        self.browser_type = browser_type
        self.calls = calls
        self.opened = 0
        self.closed = 0

    @asynccontextmanager
    async def open_browser(self, *_args: object, **_kwargs: object) -> AsyncIterator[FakePage]:
        page = self.browser_type(self.calls)
        self.opened += 1
        try:
            yield page
        finally:
            # Closing a browser waits for it, as the real close does
            await asyncio.sleep(0)
            self.closed += 1


def install_browsers(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser], calls: Calls
) -> Browsers:
    browsers = Browsers(browser_type, calls)
    monkeypatch.setattr(scraper_module, 'open_browser', browsers.open_browser)
    monkeypatch.setattr(login, 'open_browser', browsers.open_browser)
    return browsers


def _swallowed_interrupts(
    monkeypatch: pytest.MonkeyPatch,
    browser_type: type[SignedInBrowser],
    action: Callable[[], object],
) -> list[str]:
    """Run the action once per browser call it makes, interrupting that call, and list the calls
    where the interrupt did not come out of the action or left a browser open."""
    swallowed: list[str] = []
    for at in count(1):
        calls = Calls(at)
        browsers = install_browsers(monkeypatch, browser_type, calls)
        try:
            action()
        except KeyboardInterrupt:
            if browsers.closed != browsers.opened:
                swallowed.append(f'call {at}: {calls.failed} left the browser open')
            continue
        if calls.failed is None:
            assert at > 1, 'the action never called the browser'
            break
        swallowed.append(f'call {at}: {calls.failed}')
    return swallowed


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    install_fake_clock(monkeypatch)
    monkeypatch.setattr(authenticated_strategy, 'SINGLE_JOB_PANEL_TIMEOUT', 0.2)
    yield
    # On Python 3.10 asyncio.run leaves the task an interrupt escaped from with its exception
    # unretrieved, and asyncio logs it whenever that task is collected. Collecting here keeps
    # the log inside these tests instead of in whichever test runs next.
    gc.collect()


@pytest.mark.parametrize(
    'browser_type',
    [
        SignedInBrowser,
        ApplyButtonBrowser,
        ServerActionBrowser,
        StillRenderingBrowser,
        UnrenderedJobBrowser,
        RememberedBrowser,
        EmptyJarBrowser,
        LeftLinkedinBrowser,
    ],
)
def test_ctrl_c_stops_a_single_job_scrape(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser]
) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    errors: list[str] = []

    def scrape() -> None:
        scraper = LinkedinScraper()
        scraper.on(Events.ERROR, errors.append)
        scraper.scrape_job(JOB_ID, apply_link=True)

    assert _swallowed_interrupts(monkeypatch, browser_type, scrape) == []
    assert errors == []


@pytest.mark.parametrize(
    'browser_type', [TwoTabsBrowser, ServerActionBrowser, EmptyJarBrowser, LeftLinkedinBrowser]
)
def test_an_interrupt_in_a_search_reaches_the_caller_of_run(
    monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser]
) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    errors: list[str] = []

    def search() -> None:
        scraper = LinkedinScraper()
        scraper.on(Events.ERROR, errors.append)
        options = QueryOptions(locations=['103350119'], limit=1, apply_link=True)
        scraper.run(Query(query='engineer', options=options))

    assert _swallowed_interrupts(monkeypatch, browser_type, search) == []
    assert errors == []


def test_ctrl_c_stops_a_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def sign_in() -> None:
        login.sign_in(tmp_path / 'profile')

    assert _swallowed_interrupts(monkeypatch, SignInPageBrowser, sign_in) == []


def test_a_login_interrupted_while_the_browser_closes_leaves_no_empty_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class ClosedWindowBrowser(SignedInBrowser):
        def is_closed(self) -> bool:
            return True

    @asynccontextmanager
    async def interrupted_close(*_args: object, **_kwargs: object) -> AsyncIterator[FakePage]:
        try:
            yield ClosedWindowBrowser()
        finally:
            raise KeyboardInterrupt

    monkeypatch.setattr(login, 'open_browser', interrupted_close)

    with pytest.raises(KeyboardInterrupt):
        login.sign_in(tmp_path / 'profile')

    assert not (tmp_path / 'profile').exists()


def test_ctrl_c_stops_the_check_for_credentials_before_a_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def has_credentials() -> None:
        asyncio.run(login.has_credentials(tmp_path))

    assert _swallowed_interrupts(monkeypatch, SignedInBrowser, has_credentials) == []


@pytest.mark.parametrize('exception', [KeyboardInterrupt, SystemExit])
def test_a_callback_stops_a_single_job_scrape_by_interrupting_or_exiting(
    monkeypatch: pytest.MonkeyPatch, exception: type[BaseException]
) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    browsers = install_browsers(monkeypatch, SignedInBrowser, Calls())
    scraper = LinkedinScraper()

    def stopping_callback(_data: EventData) -> None:
        raise exception

    scraper.on(Events.DATA, stopping_callback)

    with pytest.raises(exception):
        scraper.scrape_job(JOB_ID)
    assert (browsers.opened, browsers.closed) == (1, 1)


class LaunchedContext(SignedInContext):
    """The browser Patchright launched: its close waits for the browser, and can fail."""

    def __init__(self, close_failure: Failure | None = None) -> None:
        super().__init__(Calls())
        self.close_failure = close_failure
        self.is_closing = False
        self.is_closed = False

    async def close(self) -> None:
        self.is_closing = True
        await asyncio.sleep(0)
        if self.close_failure is not None:
            raise self.close_failure()
        self.is_closed = True


class LaunchedPage(SignedInBrowser):
    def set_default_navigation_timeout(self, _timeout: float) -> None:
        pass


class FakeChromium:
    def __init__(self, context: LaunchedContext, launch_failure: Failure) -> None:
        self.context = context
        self.launch_failure = launch_failure
        self.args: list[object] = []

    async def launch_persistent_context(
        self, _user_data_dir: str, **kwargs: object
    ) -> LaunchedContext:
        self.args.append(kwargs.get('args'))
        return self.context

    async def launch(self, **_kwargs: object) -> None:
        raise self.launch_failure()


class FakePlaywright:
    def __init__(self, chromium: FakeChromium) -> None:
        self.chromium = chromium


def install_playwright(
    monkeypatch: pytest.MonkeyPatch,
    close_failure: Failure | None = None,
    launch_failure: Failure = AssertionError,
) -> FakeChromium:
    """Patchright, launching a browser on a LaunchedPage."""
    context = LaunchedContext(close_failure)
    page = LaunchedPage()
    page.context = context
    context.tabs.append(page)
    chromium = FakeChromium(context, launch_failure)

    @asynccontextmanager
    async def async_playwright() -> AsyncIterator[FakePlaywright]:
        yield FakePlaywright(chromium)

    monkeypatch.setattr(browser, 'async_playwright', async_playwright)
    return chromium


def test_a_task_cancelled_inside_open_browser_closes_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = install_playwright(monkeypatch).context

    async def cancel_inside() -> None:
        entered = asyncio.Event()

        async def use_browser() -> None:
            async with open_browser(headless=False):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(use_browser())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_inside())

    assert context.is_closed


def test_a_task_cancelled_again_while_the_browser_closes_still_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = install_playwright(monkeypatch).context

    async def cancel_twice() -> None:
        entered = asyncio.Event()

        async def use_browser() -> None:
            async with open_browser(headless=False):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(use_browser())
        await entered.wait()
        task.cancel()
        while not context.is_closing:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(3):
            await asyncio.sleep(0)

    asyncio.run(cancel_twice())

    assert context.is_closed


@pytest.mark.parametrize(
    'raised, reaching',
    [(ValueError, CallbackException), (KeyboardInterrupt, KeyboardInterrupt)],
)
def test_a_failure_to_close_the_browser_does_not_replace_the_failure_on_its_way_out(
    monkeypatch: pytest.MonkeyPatch, raised: type[BaseException], reaching: type[BaseException]
) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    install_playwright(monkeypatch, close_failure=lambda: AttributeError('a bug while closing'))
    scraper = LinkedinScraper(headless=False)
    errors: list[str] = []
    scraper.on(Events.ERROR, errors.append)

    def failing_callback(_data: EventData) -> None:
        raise raised

    scraper.on(Events.DATA, failing_callback)

    with pytest.raises(reaching):
        scraper.scrape_job(JOB_ID)
    assert errors == []


def test_a_failure_to_close_the_browser_after_a_clean_scrape_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    install_playwright(
        monkeypatch, close_failure=lambda: AttributeError('a bug while closing the browser')
    )
    scraper = LinkedinScraper(headless=False)
    errors: list[str] = []
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID)

    assert len(errors) == 1
    assert 'a bug while closing the browser' in errors[0]
