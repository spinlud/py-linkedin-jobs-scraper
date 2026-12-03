"""The warning a run logs when the signed in account shows LinkedIn in another language."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import pytest

from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy, authenticated_strategy
from linkedin_jobs_scraper.strategies.authenticated_strategy import is_non_english
from linkedin_jobs_scraper.utils import location_picker

from .test_job_events import FakePage, _scraper

WARNING = 'not English'


class LocalizedPage(FakePage):
    """A signed in LinkedIn whose pages are in lang, except the home page, which is in the
    language of the visitor's country."""

    def __init__(self, lang: str, home_lang: str = 'it') -> None:
        super().__init__()
        self.lang = lang
        self.home_lang = home_lang
        self.lang_reads = 0

    def answer(self, script: str, arg: object) -> object:
        if script == authenticated_strategy.READ_PAGE_LANGUAGE_SCRIPT:
            self.lang_reads += 1
            return self.home_lang if urlsplit(self.url).path in ('', '/') else self.lang
        if script == authenticated_strategy.SINGLE_JOB_STATE_SCRIPT:
            return 'details'
        return super().answer(script, arg)


def _queries() -> list[Query]:
    options = QueryOptions(locations=['103350119', '101282230'], limit=1)
    return [Query(query='engineer', options=options), Query(query='designer', options=options)]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [message for message in caplog.messages if WARNING in message]


@pytest.mark.parametrize('lang', ['it', 'fr-FR', 'DE'])
def test_a_run_in_another_language_warns_once_across_its_queries_and_locations(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, lang: str
) -> None:
    page = LocalizedPage(lang)
    scraper = _scraper(monkeypatch, page)

    with caplog.at_level(logging.WARNING):
        scraper.run(_queries())

    assert len(_warnings(caplog)) == 1
    assert repr(lang) in _warnings(caplog)[0]
    assert page.lang_reads == 1


def test_each_run_warns_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scraper = _scraper(monkeypatch, LocalizedPage('it'))

    with caplog.at_level(logging.WARNING):
        scraper.run(_queries())
        scraper.scrape_job('4438239210')

    assert len(_warnings(caplog)) == 2


def test_a_single_job_in_another_language_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scraper = _scraper(monkeypatch, LocalizedPage('it'))

    with caplog.at_level(logging.WARNING):
        scraper.scrape_job('4438239210')

    assert len(_warnings(caplog)) == 1


@pytest.mark.parametrize('lang', ['en', 'en-US', 'EN-gb', ''])
def test_an_english_or_unnamed_language_does_not_warn_whatever_the_home_page_is_in(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, lang: str
) -> None:
    scraper = _scraper(monkeypatch, LocalizedPage(lang, home_lang='it'))

    with caplog.at_level(logging.WARNING):
        scraper.run(_queries())
        scraper.scrape_job('4438239210')

    assert _warnings(caplog) == []


def test_a_language_that_cannot_be_read_is_read_on_the_next_page(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class UnreadablePage(LocalizedPage):
        def answer(self, script: str, arg: object) -> object:
            answer = super().answer(script, arg)
            if script == authenticated_strategy.READ_PAGE_LANGUAGE_SCRIPT and self.lang_reads == 1:
                return None
            return answer

    page = UnreadablePage('it')
    scraper = _scraper(monkeypatch, page)

    with caplog.at_level(logging.WARNING):
        scraper.run(_queries())

    assert len(_warnings(caplog)) == 1
    assert page.lang_reads == 2


@pytest.mark.parametrize(
    'lang, expected',
    [('it', True), ('fr-FR', True), ('en', False), ('en-US', False), ('EN', False), ('', False)],
)
def test_non_english_is_a_named_language_other_than_english(lang: str, expected: bool) -> None:
    assert is_non_english(lang) is expected


class MismatchedLocationPage(LocalizedPage):
    """A results page applying another location than the one asked for."""

    def answer(self, script: str, arg: object) -> object:
        if script == location_picker.READ_CONTROL_TEXT_SCRIPT:
            return 'Germany'
        return super().answer(script, arg)


def test_a_search_skipped_for_its_location_still_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    page = MismatchedLocationPage('it')
    scraper = _scraper(monkeypatch, page)
    strategy = AuthenticatedStrategy(scraper, scraper._emit)

    async def opened(*_args: object) -> bool:
        return True

    monkeypatch.setattr(AuthenticatedStrategy, '_open_results', opened)

    with caplog.at_level(logging.WARNING):
        applied = asyncio.run(strategy._open_at_location(page, '[tag]', 'url', False, 'Italy'))  # type: ignore[arg-type]  # a fake page

    assert applied is None
    assert len(_warnings(caplog)) == 1


def test_a_location_the_picker_cannot_resolve_still_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def failing_picker(_page: object, _name: str) -> None:
        raise location_picker.LocationPickerError('The location control never appeared')

    monkeypatch.setattr(authenticated_strategy, 'pick_location', failing_picker)
    monkeypatch.setattr(authenticated_strategy, 'LOCATION_CACHE', location_picker.LocationCache())
    scraper = _scraper(monkeypatch, LocalizedPage('it'))
    query = Query(query='engineer', options=QueryOptions(locations=['Nowhere Town'], limit=1))

    with caplog.at_level(logging.WARNING):
        scraper.run(query)

    assert any('Could not resolve location' in message for message in caplog.messages)
    assert len(_warnings(caplog)) == 1


def test_a_reloaded_picker_page_checks_the_language_after_a_missed_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class UnreadableFirstPage(LocalizedPage):
        def answer(self, script: str, arg: object) -> object:
            answer = super().answer(script, arg)
            if script == authenticated_strategy.READ_PAGE_LANGUAGE_SCRIPT and self.lang_reads == 1:
                return None
            return answer

    async def failing_picker(_page: object, _name: str) -> None:
        raise location_picker.LocationPickerError('The location control never appeared')

    monkeypatch.setattr(authenticated_strategy, 'pick_location', failing_picker)
    monkeypatch.setattr(authenticated_strategy, 'LOCATION_CACHE', location_picker.LocationCache())
    page = UnreadableFirstPage('it')
    scraper = _scraper(monkeypatch, page)
    query = Query(query='engineer', options=QueryOptions(locations=['Nowhere Town'], limit=1))

    with caplog.at_level(logging.WARNING):
        scraper.run(query)

    assert len(_warnings(caplog)) == 1
    assert page.lang_reads == 2
