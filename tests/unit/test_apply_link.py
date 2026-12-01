"""Which tab the apply link of a job is read from, and what a single job scrape reports."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventData, EventNotFound, Events
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils.browser import Error

from .test_interrupts import (
    APPLY_URL,
    JOB_ID,
    Calls,
    SignedInBrowser,
    install_browsers,
)
from .test_job_events import install_fake_clock

OTHER_URL = 'https://example.com/elsewhere'


@pytest.fixture(autouse=True)
def signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_clock(monkeypatch)
    # A session cookie, so no run looks for a profile on this machine
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')


def _apply_links(monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser]) -> list[str]:
    """The apply link a single job scrape and a search deliver, in that order."""
    install_browsers(monkeypatch, browser_type, Calls())
    delivered: list[EventData] = []
    errors: list[str] = []
    scraper = LinkedinScraper()
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID, apply_link=True)
    options = QueryOptions(locations=['103350119'], limit=1, apply_link=True)
    scraper.run(Query(query='engineer', options=options))

    assert errors == []
    return [data.apply_link for data in delivered]


class OtherTabBrowser(SignedInBrowser):
    """A tab on another site is open beside the job, and the apply button opens one more."""

    def __init__(self, calls: Calls | None = None) -> None:
        super().__init__(calls)
        self.other_tab = self.open_tab(OTHER_URL)

    def answer(self, script: str, arg: object) -> object:
        if 'applyBtn.click()' in script:
            self.open_popup_on(APPLY_URL)
            return True
        return super().answer(script, arg)


def test_the_apply_link_is_read_from_the_tab_the_button_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _apply_links(monkeypatch, OtherTabBrowser) == [APPLY_URL, APPLY_URL]


def test_a_tab_the_button_did_not_open_is_neither_read_nor_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NothingOpensBrowser(OtherTabBrowser):
        def answer(self, script: str, arg: object) -> object:
            if 'applyBtn.click()' in script:
                return True
            return super().answer(script, arg)

    install_browsers(monkeypatch, NothingOpensBrowser, Calls())
    page = NothingOpensBrowser()
    strategy = authenticated_strategy.AuthenticatedStrategy

    found = asyncio.run(strategy._extract_apply_link('[tag]', page))  # type: ignore[arg-type]  # a fake page

    assert found == {'success': False, 'error': 'No tab'}
    assert not page.other_tab.closed


class RedirectedPopup(SignedInBrowser):
    """A tab that shows the page it was opened from before it goes to the apply site."""

    def __init__(self, calls: Calls, source_url: str, readings_before_redirect: int) -> None:
        super().__init__(calls)
        self.source_url = source_url
        self.readings_left = readings_before_redirect

    @property
    def url(self) -> str:
        if self.readings_left > 0:
            self.readings_left -= 1
            return self.source_url
        return APPLY_URL

    @url.setter
    def url(self, _url: str) -> None:
        pass


def test_a_tab_still_on_the_page_it_was_opened_from_is_waited_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RedirectingBrowser(SignedInBrowser):
        def answer(self, script: str, arg: object) -> object:
            if 'applyBtn.click()' in script:
                popup = RedirectedPopup(self.calls, self.url, readings_before_redirect=3)
                popup.context = self.context
                self.open_popup(popup)
                return True
            return super().answer(script, arg)

    assert _apply_links(monkeypatch, RedirectingBrowser) == [APPLY_URL, APPLY_URL]


def test_a_tab_that_opens_after_a_slow_first_response_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SlowSiteBrowser(SignedInBrowser):
        async def open_later(self) -> None:
            # A tab opened on a url is reported once that url starts to answer
            await asyncio.sleep(2)
            self.open_popup_on(APPLY_URL)

        def answer(self, script: str, arg: object) -> object:
            if 'applyBtn.click()' in script:
                self.opening = asyncio.get_running_loop().create_task(self.open_later())
                return True
            return super().answer(script, arg)

    assert _apply_links(monkeypatch, SlowSiteBrowser) == [APPLY_URL, APPLY_URL]


def test_a_job_found_missing_is_reported_even_when_a_later_reading_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MissingJobBrowser(SignedInBrowser):
        job_state = 'not-found'
        readings = 0

        def answer(self, script: str, arg: object) -> object:
            if script == authenticated_strategy.SINGLE_JOB_STATE_SCRIPT:
                self.readings += 1
                if self.readings > 1:
                    raise Error('Execution context was destroyed')
            return super().answer(script, arg)

    install_browsers(monkeypatch, MissingJobBrowser, Calls())
    not_found: list[EventNotFound] = []
    scraper = LinkedinScraper()
    scraper.on(Events.NOT_FOUND, not_found.append)

    scraper.scrape_job(JOB_ID)

    assert not_found == [EventNotFound(job_id=JOB_ID)]
