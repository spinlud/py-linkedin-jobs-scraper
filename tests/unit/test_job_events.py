"""Which events LinkedinScraper.run emits, and what reaches its caller, when a job fails."""

from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventData, Events
from linkedin_jobs_scraper.exceptions import CallbackException
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils import page_script
from linkedin_jobs_scraper.utils.browser import Error
from linkedin_jobs_scraper.utils.job_record import RawJobDetails, RawJobRecord

scraper_module = importlib.import_module('linkedin_jobs_scraper.linkedin_scraper')

JOB_IDS = ['4438239210', '4492629290']

_real_sleep = asyncio.sleep


class FakeClock:
    """The time every polling loop reads: a sleep moves it on at once, so a timeout costs none."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        # Still a suspension point, as the real sleep is
        await _real_sleep(0)


def install_fake_clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(page_script, 'monotonic', clock.monotonic)
    monkeypatch.setattr(authenticated_strategy, 'monotonic', clock.monotonic)
    monkeypatch.setattr(asyncio, 'sleep', clock.sleep)
    return clock


class FakeContext:
    """The tabs of the browser, and the cookies it holds for LinkedIn."""

    def __init__(self, session: str | None = 'session-value') -> None:
        self.tabs: list[FakePage] = []
        self.cookie_jar: dict[str, str] = {} if session is None else {'li_at': session}

    @property
    def pages(self) -> list[FakePage]:
        # A copy, as Playwright's is: closing a tab does not change a list already read
        return list(self.tabs)

    async def cookies(self, _urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        return [{'name': name, 'value': value} for name, value in self.cookie_jar.items()]

    async def add_cookies(self, cookies: Sequence[dict[str, object]]) -> None:
        for cookie in cookies:
            self.cookie_jar[str(cookie['name'])] = str(cookie['value'])

    async def clear_cookies(self, name: str | None = None) -> None:
        if name is None:
            self.cookie_jar.clear()
        else:
            self.cookie_jar.pop(name, None)


class FakeResponse:
    """A response to a request of the page."""

    def __init__(self, url: str, body: str, status: int = 200) -> None:
        self.url = url
        self.status = status
        self.body = body

    async def text(self) -> str:
        return self.body


class FakeLocator:
    """The elements a selector matches on a page."""

    def __init__(self, page: FakePage, selector: str) -> None:
        self.page = page
        self.selector = selector

    async def count(self) -> int:
        return self.page.count_matches(self.selector)

    @property
    def first(self) -> FakeLocator:
        return self

    async def click(self, timeout: float | None = None) -> None:
        self.page.click(self.selector, timeout)


class FakeKeyboard:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def press(self, key: str) -> None:
        self.page.press(key)


class FakePage:
    """A browser signed in to LinkedIn and showing a results page with JOB_IDS on it."""

    # Whether the job shows a button to apply on the company's site
    has_apply_button = False
    # Whether a modal covers the page
    dialog_open = False

    def __init__(self, broken_job_id: str | None = None) -> None:
        self.broken_job_id = broken_job_id
        self.url = 'https://www.linkedin.com/jobs/search-results/'
        self.context = FakeContext()
        self.context.tabs.append(self)
        # The isolated_context of every evaluate, None when it was left to its default
        self.worlds: list[bool | None] = []
        self.closed = False
        self.listeners: dict[str, list[Callable[[FakePage | FakeResponse], object]]] = {
            'popup': [],
            'response': [],
        }

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        self.navigate(url)

    def navigate(self, url: str) -> None:
        self.url = url

    async def evaluate(
        self, script: str, arg: object = None, isolated_context: bool | None = None
    ) -> object:
        self.worlds.append(isolated_context)
        return self.answer(script, arg)

    def is_closed(self) -> bool:
        return self.closed

    def on(self, event: str, listener: Callable[[FakePage | FakeResponse], object]) -> None:
        assert event in ('popup', 'response')
        # Playwright stores its wrapper on the listener, which a builtin method cannot carry
        # ruff: ignore[B010] an attribute set the way Playwright sets it, on any callable
        setattr(listener, '_pw_impl_instance_', listener)
        self.listeners[event].append(listener)

    def remove_listener(
        self, event: str, listener: Callable[[FakePage | FakeResponse], object]
    ) -> None:
        assert event in ('popup', 'response')
        self.listeners[event].remove(listener)

    @property
    def popup_listeners(self) -> list[Callable[[FakePage | FakeResponse], object]]:
        return self.listeners['popup']

    def open_popup(self, popup: FakePage) -> None:
        """A tab this page opens, as a click on a link to a new window does."""
        self.context.tabs.append(popup)
        for listener in list(self.listeners['popup']):
            listener(popup)

    def respond(self, response: FakeResponse) -> None:
        """A response to a request of this page."""
        for listener in list(self.listeners['response']):
            listener(response)

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self, selector)

    @property
    def keyboard(self) -> FakeKeyboard:
        return FakeKeyboard(self)

    def count_matches(self, selector: str) -> int:
        """How many elements the selector matches; only the apply button is looked for."""
        assert selector == authenticated_strategy.Selectors.applyBtn
        return 1 if self.has_apply_button else 0

    def click(self, selector: str, timeout: float | None) -> None:
        # Playwright reads a timeout of 0 as none at all
        assert timeout is not None
        assert timeout > 0
        assert selector == authenticated_strategy.Selectors.applyBtn
        assert self.has_apply_button
        self.click_apply()

    def click_apply(self) -> None:
        """What a click on the apply button does: nothing here."""

    def press(self, key: str) -> None:
        if key == 'Escape':
            self.dialog_open = False

    async def close(self) -> None:
        self.closed = True
        self.context.tabs.remove(self)

    def answer(self, script: str, arg: object) -> object:
        if script == authenticated_strategy.GET_JOB_IDS_SCRIPT:
            return JOB_IDS
        if script == authenticated_strategy.READ_JOB_CARD_SCRIPT:
            assert isinstance(arg, list)
            return self.read_card(arg[1])
        if script == authenticated_strategy.READ_JOB_DETAILS_SCRIPT:
            assert isinstance(arg, str)
            return self.read_details(arg)
        if script == authenticated_strategy.DIALOG_OPEN_SCRIPT:
            return self.dialog_open
        if 'document.location.hostname' in script:
            return 'www.linkedin.com'
        if "'rendered'" in script:
            return 'rendered'
        if '!!document.querySelector' in script:
            return True
        return None

    def read_card(self, job_id: str) -> RawJobRecord:
        if job_id == self.broken_job_id:
            raise Error('Execution context was destroyed')
        return {
            'job_id': job_id,
            'card_texts': ['Junior Software Engineer', 'Lexroom', 'Milan (Hybrid)'],
            'card_labels': [],
            'card_img': '',
        }

    def read_details(self, job_id: str) -> RawJobDetails:
        return {
            'job_id': job_id,
            'top_texts': [
                'Lexroom',
                'Junior Software Engineer',
                'Milan, Lombardy, Italy · 5 days ago · 94 people clicked apply',
            ],
            'anchors': [],
            'button_labels': [],
            'image_labels': [],
            'company_img': '',
            'description_text': 'Lexroom is building the AI platform where legal work gets done.',
            'description_html': '<p>Lexroom is building the AI platform where legal work gets done.</p>',
            'about_texts': [],
            'company_texts': ['Lexroom', '201-500 employees'],
            'company_description_text': '',
            'people_settled': True,
            'people_groups': [],
        }


def fake_browser(page: FakePage) -> object:
    """An open_browser that hands out the given page, and records nothing else."""

    @asynccontextmanager
    async def open_browser(*_args: object, **_kwargs: object) -> AsyncIterator[FakePage]:
        yield page

    return open_browser


def _scraper(monkeypatch: pytest.MonkeyPatch, page: FakePage) -> LinkedinScraper:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(page))
    install_fake_clock(monkeypatch)
    return LinkedinScraper()


def _query(limit: int) -> Query:
    return Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=limit))


def test_an_exception_in_a_data_callback_reaches_the_caller_of_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scraper = _scraper(monkeypatch, FakePage())
    delivered: list[str] = []
    errors: list[str] = []

    def failing_callback(data: EventData) -> None:
        delivered.append(data.job_id)
        raise ValueError('bug in the callback')

    scraper.on(Events.DATA, failing_callback)
    scraper.on(Events.ERROR, errors.append)

    with pytest.raises(CallbackException, match='bug in the callback'):
        scraper.run(_query(limit=2))

    assert delivered == JOB_IDS[:1]
    assert errors == []


def test_a_job_the_browser_fails_on_is_an_error_event_and_the_run_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scraper = _scraper(monkeypatch, FakePage(broken_job_id=JOB_IDS[0]))
    delivered: list[str] = []
    errors: list[str] = []
    scraper.on(Events.DATA, lambda data: delivered.append(data.job_id))
    scraper.on(Events.ERROR, errors.append)

    scraper.run(_query(limit=1))

    assert delivered == JOB_IDS[1:]
    assert len(errors) == 1
    assert 'Execution context was destroyed' in errors[0]


def test_a_job_read_wrong_is_an_error_event_naming_the_field_and_the_run_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ChangedPage(FakePage):
        def answer(self, script: str, arg: object) -> object:
            answer = super().answer(script, arg)
            if script == authenticated_strategy.READ_JOB_DETAILS_SCRIPT and arg == JOB_IDS[0]:
                return {**self.read_details(JOB_IDS[0]), 'company_img': None}
            return answer

    scraper = _scraper(monkeypatch, ChangedPage())
    delivered: list[str] = []
    errors: list[str] = []
    scraper.on(Events.DATA, lambda data: delivered.append(data.job_id))
    scraper.on(Events.ERROR, errors.append)

    scraper.run(_query(limit=1))

    assert delivered == JOB_IDS[1:]
    assert len(errors) == 1
    assert 'company_img: expected a string, found NoneType' in errors[0]


def test_a_company_section_without_text_yet_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StreamingPage(FakePage):
        reads = 0

        def read_details(self, job_id: str) -> RawJobDetails:
            self.reads += 1
            details = super().read_details(job_id)
            if self.reads == 1:
                details['company_texts'] = ['', ' ']
            return details

    scraper = _scraper(monkeypatch, StreamingPage())
    delivered: list[str] = []
    scraper.on(Events.DATA, lambda data: delivered.append(data.company_employee_count))

    scraper.run(_query(limit=1))

    assert delivered == ['201-500 employees']


class UnsettledPeoplePage(FakePage):
    """The people of a job never load, and the panel says the first job is promoted."""

    def read_details(self, job_id: str) -> RawJobDetails:
        details = super().read_details(job_id)
        details['people_settled'] = False
        if job_id == JOB_IDS[0]:
            details['top_texts'].append('Promoted by hirer · Responses managed off LinkedIn')
        return details


@pytest.mark.parametrize(
    'skip_promoted_jobs, job_id', [(False, JOB_IDS[0]), (True, JOB_IDS[1])], ids=['read', 'skipped']
)
def test_a_searched_job_is_delivered_with_a_warning_when_its_people_never_load(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    skip_promoted_jobs: bool,
    job_id: str,
) -> None:
    scraper = _scraper(monkeypatch, UnsettledPeoplePage())
    delivered: list[EventData] = []
    scraper.on(Events.DATA, delivered.append)
    options = QueryOptions(locations=['103350119'], limit=1, skip_promoted_jobs=skip_promoted_jobs)

    with caplog.at_level(logging.WARNING):
        scraper.run(Query(query='engineer', options=options))

    (data,) = delivered
    assert data.job_id == job_id
    assert data.company_employee_count == '201-500 employees'
    assert data.hiring_team == []
    # A skipped job has no record for the warning to be about
    (warning,) = [text for text in caplog.messages if 'its hiring team is unknown' in text]
    assert job_id in warning


class MisreadProbeBrowser(FakePage):
    """The page answers `misread` to the script containing `probe`."""

    def __init__(self, probe: str, misread: object, broken_job_id: str | None = None) -> None:
        super().__init__(broken_job_id)
        self.probe = probe
        self.misread = misread

    def answer(self, script: str, arg: object) -> object:
        if self.probe in script:
            return self.misread
        return super().answer(script, arg)


MISREAD_TIMINGS = ['0', [1795614876986.7], [1795614876986.7, '0']]


@pytest.mark.parametrize('reading', MISREAD_TIMINGS)
def test_a_pace_that_cannot_be_read_does_not_replace_the_exception_of_a_callback(
    monkeypatch: pytest.MonkeyPatch, reading: object
) -> None:
    scraper = _scraper(monkeypatch, MisreadProbeBrowser('performance.timeOrigin', reading))

    def failing_callback(_data: EventData) -> None:
        raise ValueError('bug in the callback')

    scraper.on(Events.DATA, failing_callback)

    with pytest.raises(CallbackException, match='bug in the callback'):
        scraper.run(_query(limit=2))


@pytest.mark.parametrize('reading', MISREAD_TIMINGS)
def test_a_pace_that_cannot_be_read_is_a_warning_and_leaves_the_pace_alone(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, reading: object
) -> None:
    scraper = _scraper(monkeypatch, MisreadProbeBrowser('performance.timeOrigin', reading))
    pace = scraper.pacer.delay
    delivered: list[str] = []
    errors: list[str] = []
    scraper.on(Events.DATA, lambda data: delivered.append(data.job_id))
    scraper.on(Events.ERROR, errors.append)

    with caplog.at_level(logging.WARNING):
        scraper.run(_query(limit=2))

    assert delivered == JOB_IDS
    assert errors == []
    assert scraper.pacer.delay == pace
    assert scraper.pacer.throttled_count == 0
    # Once as the page opens, then once after each job
    assert sum('Failed to read the pace' in message for message in caplog.messages) == 3


def test_a_page_status_that_cannot_be_read_does_not_end_a_search_in_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UnrenderedPageBrowser(MisreadProbeBrowser):
        """The second page of results never renders."""

        searches = 0

        def navigate(self, url: str) -> None:
            super().navigate(url)
            self.searches += '/jobs/search' in url

        def answer(self, script: str, arg: object) -> object:
            if 'querySelectorAll(selector).length' in script:
                return 0
            if 'document.title' in script or '!document.querySelector(appShell) &&' in script:
                return None
            return super().answer(script, arg)

    page = UnrenderedPageBrowser('navigation.responseStatus : null;', '200')
    scraper = _scraper(monkeypatch, page)
    errors: list[str] = []
    scraper.on(Events.ERROR, errors.append)

    scraper.run(_query(limit=3))

    # Opened a second time, as a page that is not throttled is
    assert page.searches == 3
    assert errors == []


class MisreadSessionBrowser(MisreadProbeBrowser):
    """The session probe answers wrong while the first job is the one open."""

    def __init__(self, probe: str, answer: object) -> None:
        super().__init__(probe, answer, broken_job_id=JOB_IDS[0])
        self.misreads = False

    def read_card(self, job_id: str) -> RawJobRecord:
        self.misreads = job_id == JOB_IDS[0]
        return super().read_card(job_id)

    def answer(self, script: str, arg: object) -> object:
        if not self.misreads:
            return FakePage.answer(self, script, arg)
        return super().answer(script, arg)


def test_a_session_that_cannot_be_read_does_not_replace_the_error_of_a_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scraper = _scraper(monkeypatch, MisreadSessionBrowser('document.location.hostname', 1))
    delivered: list[str] = []
    errors: list[str] = []
    scraper.on(Events.DATA, lambda data: delivered.append(data.job_id))
    scraper.on(Events.ERROR, errors.append)

    scraper.run(_query(limit=1))

    assert delivered == JOB_IDS[1:]
    assert len(errors) == 1
    assert 'Execution context was destroyed' in errors[0]


@pytest.mark.parametrize('exception', [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize('event', [Events.BEGIN, Events.DATA, Events.ERROR, Events.METRICS])
def test_a_callback_stops_a_run_by_interrupting_or_exiting(
    monkeypatch: pytest.MonkeyPatch, event: Events, exception: type[BaseException]
) -> None:
    scraper = _scraper(monkeypatch, FakePage(broken_job_id=JOB_IDS[0]))
    errors: list[str] = []

    def stopping_callback(_value: object) -> None:
        raise exception

    if event is not Events.ERROR:
        scraper.on(Events.ERROR, errors.append)
    scraper.on(event, stopping_callback)

    with pytest.raises(exception):
        scraper.run(_query(limit=1))

    assert all('Execution context was destroyed' in error for error in errors)
