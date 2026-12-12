"""A browser that dies, fails to close, or is interrupted while it probes, and what reaches the
caller."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest

from linkedin_jobs_scraper.events import EventData, Events
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.utils import browser
from linkedin_jobs_scraper.utils.browser import Error, open_browser, resolve_masked_user_agent
from linkedin_jobs_scraper.utils.job_record import RawJobDetails, RawJobRecord
from tests.unit.test_interrupts import install_playwright
from tests.unit.test_job_events import JOB_IDS, FakeContext, FakePage, _scraper

BROWSER_CLOSED = 'Target page, context or browser has been closed'


class DyingPage(FakePage):
    """Chrome exits once the details of the first job have been read."""

    def __init__(self) -> None:
        super().__init__()
        self.calls_after_closing = 0

    def answer(self, script: str, arg: object) -> object:
        if self.closed:
            self.calls_after_closing += 1
            raise Error(BROWSER_CLOSED)
        return super().answer(script, arg)

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        if self.closed:
            self.calls_after_closing += 1
            raise Error(BROWSER_CLOSED)
        await super().goto(url, wait_until)

    def read_details(self, job_id: str) -> RawJobDetails:
        details = super().read_details(job_id)
        self.closed = True
        return details


def test_a_browser_that_dies_mid_search_ends_its_query_with_an_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = DyingPage()
    scraper = _scraper(monkeypatch, page)
    delivered: list[EventData] = []
    errors: list[str] = []
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)

    scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=10)))

    assert [data.job_id for data in delivered] == JOB_IDS[:1]
    assert len(errors) == 1
    assert 'closed' in errors[0]
    # Nothing waits out a polling loop on a browser that is gone
    assert page.calls_after_closing <= 1


def test_ctrl_c_in_a_callback_asks_the_page_nothing_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CountingPage(FakePage):
        scripts_after_interrupt = 0
        interrupted = False

        def answer(self, script: str, arg: object) -> object:
            if self.interrupted:
                self.scripts_after_interrupt += 1
            return super().answer(script, arg)

    page = CountingPage()
    scraper = _scraper(monkeypatch, page)

    def interrupting(_data: EventData) -> None:
        page.interrupted = True
        raise KeyboardInterrupt

    scraper.on(Events.DATA, interrupting)

    with pytest.raises(KeyboardInterrupt):
        scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=1)))

    assert page.scripts_after_interrupt == 0


class InterruptedProbe:
    """A User-Agent probe interrupted while it opens its page, whose close then fails."""

    def __init__(self) -> None:
        self.chromium = self

    async def launch(self, **_kwargs: object) -> InterruptedProbe:
        return self

    async def new_page(self) -> None:
        raise KeyboardInterrupt

    async def close(self) -> None:
        raise Error(BROWSER_CLOSED)


def test_ctrl_c_while_probing_the_user_agent_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser, '_masked_user_agents', {})

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(resolve_masked_user_agent(InterruptedProbe(), None))  # type: ignore[arg-type]  # a fake playwright


class CountingContext(FakeContext):
    """Cookies whose reads after the page closed are counted."""

    def __init__(self, page: FakePage) -> None:
        super().__init__()
        self.page = page
        self.reads_after_closing = 0

    async def cookies(self, urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        if self.page.closed:
            self.reads_after_closing += 1
        return await super().cookies(urls)


class DyingBeforeDetailsPage(DyingPage):
    """Chrome exits while the card of the first job is read."""

    def __init__(self) -> None:
        super().__init__()
        self.counting_context = CountingContext(self)
        self.counting_context.tabs.append(self)
        self.context = self.counting_context

    def read_card(self, job_id: str) -> RawJobRecord:
        self.closed = True
        raise Error(BROWSER_CLOSED)


def test_a_browser_that_dies_mid_job_is_one_error_event_and_no_session_judgement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = DyingBeforeDetailsPage()
    scraper = _scraper(monkeypatch, page)
    errors: list[str] = []
    scraper.on(Events.ERROR, errors.append)

    scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=10)))

    assert len(errors) == 1
    assert 'The browser closed' in errors[0]
    assert page.counting_context.reads_after_closing == 0


def _forbid_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail() -> object:
        raise AssertionError('async_playwright must not start when the profile is locked')

    monkeypatch.setattr(browser, 'async_playwright', _fail)


def test_open_browser_fails_fast_when_profile_has_regular_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / 'chrome-profile'
    profile.mkdir()
    (profile / 'SingletonLock').write_text('locked')
    _forbid_playwright(monkeypatch)

    async def launch() -> None:
        async with open_browser(headless=False, chrome_user_data_dir=str(profile)):
            pass

    with pytest.raises(Error, match=str(profile.resolve())):
        asyncio.run(launch())


def test_open_browser_fails_fast_when_profile_has_dangling_lock_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / 'chrome-profile'
    profile.mkdir()
    # Real Chrome writes SingletonLock as a dangling symlink to <hostname>-<pid>.
    (profile / 'SingletonLock').symlink_to('macbook-99999')
    _forbid_playwright(monkeypatch)

    async def launch() -> None:
        async with open_browser(headless=True, chrome_user_data_dir=str(profile)):
            pass

    with pytest.raises(Error, match=str(profile.resolve())):
        asyncio.run(launch())


def test_open_browser_launches_when_persistent_profile_has_no_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / 'chrome-profile'
    profile.mkdir()
    chromium = install_playwright(monkeypatch)

    async def launch() -> None:
        async with open_browser(headless=False, chrome_user_data_dir=str(profile)):
            pass

    asyncio.run(launch())
    assert chromium.context.is_closed
