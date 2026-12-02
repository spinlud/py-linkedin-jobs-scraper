"""How the scraping flow reads pages that are late, failing or repeated."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence

import pytest

from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy, authenticated_strategy
from linkedin_jobs_scraper.strategies.authenticated_strategy import RunProgress
from linkedin_jobs_scraper.utils import location_picker
from linkedin_jobs_scraper.utils.browser import Error
from linkedin_jobs_scraper.utils.location_picker import read_applied_location
from linkedin_jobs_scraper.utils.page_script import MIN_SCRIPT_TIMEOUT
from linkedin_jobs_scraper.utils.session import is_linkedin_host, wait_for_linkedin
from tests.unit.test_job_events import (
    JOB_IDS,
    FakeContext,
    FakePage,
    _scraper,
    install_fake_clock,
)
from tests.unit.test_page_script import BlockedPage


@pytest.mark.parametrize('limit', [0, 50])
def test_a_page_of_ids_already_seen_ends_the_results_whatever_the_limit(limit: int) -> None:
    progress = RunProgress(limit)
    # One delivered, one skipped as promoted on the page before
    progress.processed_ids.add('1')
    progress.seen_ids.update(['1', '2'])

    assert progress.is_exhausted(['1', '2'])
    assert not progress.is_exhausted(['1', '2', '3'])


@pytest.mark.parametrize('limit', [0, 5000])
def test_pagination_stops_at_the_ceiling_whatever_the_limit(limit: int) -> None:
    assert RunProgress(limit).is_past_ceiling(40)


class FailingAfterIdsPage(FakePage):
    """Answers the job ids once, then fails every read, as a page under a stalled evaluate."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def answer(self, script: str, arg: object) -> object:
        if script == authenticated_strategy.GET_JOB_IDS_SCRIPT:
            self.reads += 1
            if self.reads > 1:
                raise Error('Execution context was destroyed')
        return super().answer(script, arg)


def test_a_failed_read_does_not_erase_the_job_ids_already_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_clock(monkeypatch)

    job_ids = asyncio.run(
        AuthenticatedStrategy._wait_for_stable_job_ids(FailingAfterIdsPage(), timeout=2)  # type: ignore[arg-type]  # a fake page
    )

    assert job_ids == JOB_IDS


def test_waiting_for_linkedin_holds_its_deadline_while_an_evaluate_blocks() -> None:
    timeout = 0.3
    start = time.monotonic()

    landed = asyncio.run(wait_for_linkedin(BlockedPage(), timeout=timeout))  # type: ignore[arg-type]  # a fake page

    assert landed is False
    assert time.monotonic() - start < timeout + MIN_SCRIPT_TIMEOUT + 0.5


class LateControlPage(FakePage):
    """A results page whose location control paints a few reads after its cards."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def answer(self, script: str, arg: object) -> object:
        if script == location_picker.READ_CONTROL_LABEL_SCRIPT:
            self.reads += 1
            return 'Location Italy' if self.reads > 2 else None
        return super().answer(script, arg)


def test_the_applied_location_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_clock(monkeypatch)

    applied = asyncio.run(read_applied_location(LateControlPage()))  # type: ignore[arg-type]  # a fake page

    assert applied == 'Italy'


class FailingCookiesContext(FakeContext):
    async def cookies(self, _urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        raise Error('Target page, context or browser has been closed')


def test_a_cookie_jar_that_cannot_be_read_says_nothing_about_the_session() -> None:
    page = FakePage()
    page.context = FailingCookiesContext()

    lost = asyncio.run(AuthenticatedStrategy._is_session_lost(page))  # type: ignore[arg-type]  # a fake page

    assert lost is False


class UrlScopedContext(FakeContext):
    """A jar holding the session for LinkedIn, and sending it to no other site."""

    async def cookies(self, urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        assert isinstance(urls, str)
        return await super().cookies() if urls.startswith('https://www.linkedin.com/') else []


class LeavingLinkedinPage(FakePage):
    """A LinkedIn page that navigates off LinkedIn once its hostname has been read."""

    def __init__(self) -> None:
        super().__init__()
        self.context = UrlScopedContext()

    def answer(self, script: str, arg: object) -> object:
        if 'hostname' in script:
            self.navigate('https://third-party.test/')
            return 'www.linkedin.com'
        return super().answer(script, arg)


def test_a_page_that_leaves_linkedin_while_judged_says_nothing_about_the_session() -> None:
    lost = asyncio.run(AuthenticatedStrategy._is_session_lost(LeavingLinkedinPage()))  # type: ignore[arg-type]  # a fake page

    assert lost is False


@pytest.mark.parametrize(
    ('hostname', 'is_linkedin'),
    [
        ('www.linkedin.com', True),
        ('linkedin.com', True),
        ('uk.linkedin.com', True),
        ('notlinkedin.com', False),
        ('linkedin.com.example', False),
        ('', False),
        (None, False),
    ],
)
def test_only_linkedin_and_its_subdomains_are_linkedin(
    hostname: str | None, is_linkedin: bool
) -> None:
    assert is_linkedin_host(hostname) is is_linkedin


class UnreadableListPage(FakePage):
    """A results page whose job list fails every read."""

    def answer(self, script: str, arg: object) -> object:
        if script == authenticated_strategy.GET_JOB_IDS_SCRIPT:
            raise Error('Execution context was destroyed')
        return super().answer(script, arg)


def test_a_list_never_read_is_not_taken_for_an_empty_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_clock(monkeypatch)

    job_ids = asyncio.run(
        AuthenticatedStrategy._wait_for_stable_job_ids(UnreadableListPage(), timeout=2)  # type: ignore[arg-type]  # a fake page
    )

    assert job_ids is None


def test_a_search_whose_list_cannot_be_read_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scraper = _scraper(monkeypatch, UnreadableListPage())

    with caplog.at_level(logging.DEBUG):
        scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=2)))

    assert 'The job list could not be read' in caplog.text
    assert 'No jobs found' not in caplog.text


class NoLocationNamedPage(FakePage):
    """A results page whose location control names no location."""

    def __init__(self) -> None:
        super().__init__()
        self.label_reads = 0

    def answer(self, script: str, arg: object) -> object:
        if script == location_picker.READ_CONTROL_LABEL_SCRIPT:
            self.label_reads += 1
            return None
        return super().answer(script, arg)


def test_the_applied_location_is_not_waited_for_when_none_is_expected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_clock(monkeypatch)
    page = NoLocationNamedPage()
    scraper = _scraper(monkeypatch, page)
    strategy = AuthenticatedStrategy(scraper, scraper._emit)

    async def opened(*_args: object) -> bool:
        return True

    monkeypatch.setattr(AuthenticatedStrategy, '_open_results', opened)

    applied = asyncio.run(strategy._open_at_location(page, '[tag]', 'url', False, ''))  # type: ignore[arg-type]  # a fake page

    assert applied == ''
    assert page.label_reads == 1
