"""The ways a page of results, a card or a location can end, as LinkedinScraper.run reports them."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from typing import TypeAlias
from urllib.parse import parse_qs, urlsplit

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventBegin, EventMetrics, Events
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils.browser import Error
from linkedin_jobs_scraper.utils.job_record import JobDetails, RawJobDetails
from linkedin_jobs_scraper.utils.location_picker import (
    READ_CONTROL_TEXT_SCRIPT,
    LocationCache,
    PickedLocation,
)

from .test_job_events import FakePage, fake_browser, install_fake_clock, scraper_module

Event: TypeAlias = tuple[str, object]


class ResultsBrowser(FakePage):
    """A signed in browser, and the pages of results LinkedIn has for it, the last one of which is
    served past the end too."""

    def __init__(self, *pages: Sequence[str], labels: Sequence[str] = ()) -> None:
        super().__init__()
        self.pages = pages
        self.labels = iter(labels)
        # The `start` of each page of results opened
        self.opened: list[int] = []
        self.unrendered_openings: set[int] = set()
        self.card_states: dict[str, str] = {}
        self.cards_gone: set[str] = set()
        self.without_details: set[str] = set()
        self.guest_openings: set[int] = set()
        # What the header over the results reads, when it is not the default
        self.total_text: str | None = None
        self.promoted: set[str] = set()
        # Jobs promoted on their detail panel only
        self.panel_promoted: set[str] = set()

    def navigate(self, url: str) -> None:
        super().navigate(url)
        if '/jobs/search' in url:
            self.opened.append(int(parse_qs(urlsplit(url).query)['start'][0]))

    @property
    def _job_ids(self) -> Sequence[str]:
        opening = len(self.opened)
        if opening in self.unrendered_openings | self.guest_openings:
            return []
        return self.pages[min(self.opened[-1] // 25, len(self.pages) - 1)]

    def answer(self, script: str, arg: object) -> object:
        if script == authenticated_strategy.GET_JOB_IDS_SCRIPT:
            return list(self._job_ids)
        if script == authenticated_strategy.RESULTS_TOTAL_TEXT_SCRIPT:
            if self.total_text is not None:
                return self.total_text
            return '0 results' if self.pages == ([],) else ''
        if script == READ_CONTROL_TEXT_SCRIPT:
            return next(self.labels, 'Italy')
        if script == authenticated_strategy.READ_JOB_CARD_SCRIPT:
            assert isinstance(arg, list)
            if arg[1] in self.cards_gone:
                return None
            if arg[1] in self.promoted:
                return {
                    'job_id': arg[1],
                    'card_texts': ['Engineer', 'Lexroom', 'Milan (Hybrid)', 'Promoted'],
                    'card_labels': [],
                    'card_img': '',
                }
        if script == authenticated_strategy.READ_JOB_DETAILS_SCRIPT and arg in self.without_details:
            return None
        if '!document.querySelector(appShell) &&' in script:
            return len(self.opened) in self.guest_openings
        if '!!document.querySelector' in script:
            return bool(self._job_ids)
        if 'querySelectorAll(selector).length' in script:
            return len(self._job_ids)
        if "'rendered'" in script:
            assert isinstance(arg, str)
            return self.card_states.get(arg.split('-ref-')[1].rstrip('"]'), 'rendered')
        return super().answer(script, arg)

    def read_details(self, job_id: str) -> RawJobDetails:
        details = super().read_details(job_id)
        if job_id in self.panel_promoted:
            details['top_texts'].append('Promoted by hirer · Responses managed off LinkedIn')
        return details


def _search(
    monkeypatch: pytest.MonkeyPatch,
    browser: ResultsBrowser,
    limit: int,
    location: str = '1',
    page_offset: int = 0,
    skip_promoted_jobs: bool = False,
    apply_link: bool = False,
) -> list[Event]:
    """The events of a search, in order: the id of each job, and the counts of the metrics as
    (processed, failed, missed), followed by the skipped count when there is one."""
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(browser))
    install_fake_clock(monkeypatch)
    events: list[Event] = []

    def on_begin(begin: EventBegin) -> None:
        events.append(('begin', begin.resolved_location))

    def on_metrics(metrics: EventMetrics) -> None:
        events.append(('metrics', (metrics.processed, metrics.failed, metrics.missed)))
        if metrics.skipped:
            events.append(('skipped', metrics.skipped))

    scraper = LinkedinScraper()
    scraper.on(Events.BEGIN, on_begin)
    scraper.on(Events.DATA, lambda data: events.append(('data', data.job_id)))
    scraper.on(Events.ERROR, lambda error: events.append(('error', error)))
    scraper.on(Events.METRICS, on_metrics)
    scraper.on(Events.INVALID_SESSION, lambda: events.append(('invalid session', None)))
    scraper.on(Events.END, lambda: events.append(('end', None)))
    options = QueryOptions(
        locations=[location],
        limit=limit,
        page_offset=page_offset,
        skip_promoted_jobs=skip_promoted_jobs,
        apply_link=apply_link,
    )
    scraper.run(Query(query='engineer', options=options))
    return events


def _data(events: list[Event]) -> list[object]:
    return [value for name, value in events if name == 'data']


def test_a_card_that_left_the_list_is_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1', '2', '3'])
    browser.card_states['1'] = 'missing'
    browser.cards_gone.add('2')

    assert _search(monkeypatch, browser, limit=1) == [
        ('begin', 'Italy'),
        ('data', '3'),
        ('metrics', (1, 0, 0)),
        ('end', None),
    ]


def test_a_card_or_details_that_never_render_are_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1', '2', '3'])
    browser.card_states['1'] = 'pending'
    browser.without_details.add('2')

    assert _search(monkeypatch, browser, limit=1) == [
        ('begin', 'Italy'),
        ('data', '3'),
        ('metrics', (1, 2, 0)),
        ('end', None),
    ]


def test_a_search_goes_on_to_the_next_page_until_its_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1', '2'], ['2', '3', '4'])

    assert _search(monkeypatch, browser, limit=3) == [
        ('begin', 'Italy'),
        ('data', '1'),
        ('data', '2'),
        ('metrics', (2, 0, 0)),
        # A job the first page delivered is not delivered again
        ('data', '3'),
        ('metrics', (3, 0, 0)),
        ('end', None),
    ]
    assert browser.opened == [0, 25]


def test_an_unlimited_search_ends_when_a_page_has_no_new_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1', '2'], ['3'])

    assert _search(monkeypatch, browser, limit=0) == [
        ('begin', 'Italy'),
        ('data', '1'),
        ('data', '2'),
        ('metrics', (2, 0, 0)),
        ('data', '3'),
        ('metrics', (3, 0, 0)),
        ('end', None),
    ]
    assert browser.opened == [0, 25, 50]


def test_an_unlimited_search_asks_for_no_page_past_a_thousand_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(*([str(page)] for page in range(50)))

    assert len(_data(_search(monkeypatch, browser, limit=0))) == 40
    assert browser.opened == list(range(0, 1000, 25))


def _pagination_logs(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if 'Pagination' in record.getMessage() or 'results LinkedIn reported' in record.getMessage()
    ]


@pytest.mark.parametrize(
    ('limit', 'skip_promoted_jobs'), [(2, False), (0, False), (2, True)], ids=str
)
def test_a_search_of_one_exact_result_opens_no_other_page(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    limit: int,
    skip_promoted_jobs: bool,
) -> None:
    caplog.set_level(logging.INFO, logger=Config.LOGGER_NAMESPACE)
    # Past the end LinkedIn renders no card, which a next page would wait for and retry
    browser = ResultsBrowser(['1'], [])
    browser.total_text = '1 result'

    events = _search(monkeypatch, browser, limit=limit, skip_promoted_jobs=skip_promoted_jobs)

    assert _data(events) == ['1']
    assert browser.opened == [0]
    assert _pagination_logs(caplog) == [
        (logging.INFO, '[engineer][1]\tReached the 1 results LinkedIn reported, stop')
    ]


def test_a_search_of_one_promoted_result_skipped_opens_no_other_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], [])
    browser.total_text = '1 result'
    browser.promoted.add('1')

    assert _data(_search(monkeypatch, browser, limit=2, skip_promoted_jobs=True)) == []
    assert browser.opened == [0]


def test_jobs_promoted_on_their_panel_are_skipped_and_do_not_use_up_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The second page repeats a job skipped on the first
    browser = ResultsBrowser(['1', '2', '3'], ['2', '4', '5'])
    browser.panel_promoted |= {'1', '2'}

    assert _search(monkeypatch, browser, limit=2, skip_promoted_jobs=True) == [
        ('begin', 'Italy'),
        ('data', '3'),
        ('metrics', (1, 0, 0)),
        ('skipped', 2),
        ('data', '4'),
        ('metrics', (2, 0, 0)),
        ('skipped', 2),
        ('end', None),
    ]


def test_a_job_promoted_on_its_panel_is_delivered_when_promoted_jobs_are_not_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1', '2'])
    browser.panel_promoted.add('1')

    assert _search(monkeypatch, browser, limit=1) == [
        ('begin', 'Italy'),
        ('data', '1'),
        ('metrics', (1, 0, 0)),
        ('end', None),
    ]


def test_the_apply_link_of_a_job_skipped_on_its_panel_is_not_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolved: list[str] = []

    async def resolve(_tag: str, _page: object, details: JobDetails) -> str:
        resolved.append(details.job_id)
        return ''

    monkeypatch.setattr(
        authenticated_strategy.AuthenticatedStrategy, '_resolve_apply_link', resolve
    )
    browser = ResultsBrowser(['1', '2'])
    browser.panel_promoted.add('1')

    events = _search(monkeypatch, browser, limit=1, skip_promoted_jobs=True, apply_link=True)

    assert _data(events) == ['2']
    assert resolved == ['2']


def test_a_search_whose_exact_total_fits_its_first_page_opens_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser([str(job) for job in range(25)], [])
    browser.total_text = '25 results'

    assert len(_data(_search(monkeypatch, browser, limit=30))) == 25
    assert browser.opened == [0]


def test_a_search_from_an_offset_stops_at_its_exact_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(
        [str(job) for job in range(25)], [str(job) for job in range(25, 30)], []
    )
    browser.total_text = '30 results'

    events = _search(monkeypatch, browser, limit=30, page_offset=1)

    assert _data(events) == [str(job) for job in range(25, 30)]
    assert browser.opened == [25]


def test_a_search_whose_exact_total_runs_past_a_page_goes_on_to_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser([str(job) for job in range(25)], ['25'], [])
    browser.total_text = '26 results'

    assert len(_data(_search(monkeypatch, browser, limit=0))) == 26
    assert browser.opened == [0, 25]


@pytest.mark.parametrize('total_text', ['99+ results', ''])
def test_a_search_whose_total_is_capped_or_unread_goes_on_to_the_next_page(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, total_text: str
) -> None:
    caplog.set_level(logging.INFO, logger=Config.LOGGER_NAMESPACE)
    browser = ResultsBrowser(['1'], ['2'])
    browser.total_text = total_text
    browser.unrendered_openings.add(2)

    assert _data(_search(monkeypatch, browser, limit=2)) == ['1', '2']
    # The next page is opened, and opened once more when it does not render
    assert browser.opened == [0, 25, 25]
    levels = [level for level, _ in _pagination_logs(caplog)]
    assert levels == [logging.INFO, logging.WARNING]


def test_a_search_of_one_capped_result_goes_on_to_the_next_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], ['2'])
    browser.total_text = '1+ results'

    assert _data(_search(monkeypatch, browser, limit=2)) == ['1', '2']
    assert browser.opened == [0, 25]


def test_a_search_that_matches_nothing_begins_and_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _search(monkeypatch, ResultsBrowser([]), limit=1) == [('begin', 'Italy'), ('end', None)]


def test_a_page_that_never_renders_begins_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1'])
    browser.unrendered_openings.add(1)

    assert _search(monkeypatch, browser, limit=1) == [('end', None)]
    assert browser.opened == [0]


def test_a_next_page_that_does_not_render_is_opened_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], ['2'])
    browser.unrendered_openings.add(2)

    assert _data(_search(monkeypatch, browser, limit=2)) == ['1', '2']
    assert browser.opened == [0, 25, 25]


def test_a_next_page_that_does_not_render_twice_ends_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], ['2'])
    browser.unrendered_openings |= {2, 3}

    assert _search(monkeypatch, browser, limit=2) == [
        ('begin', 'Italy'),
        ('data', '1'),
        ('metrics', (1, 0, 0)),
        ('end', None),
    ]
    assert browser.opened == [0, 25, 25]


def test_a_session_refused_on_the_next_page_is_rebuilt_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], ['2'])
    browser.guest_openings |= {2, 3, 4}

    assert _search(monkeypatch, browser, limit=2) == [
        ('begin', 'Italy'),
        ('data', '1'),
        ('metrics', (1, 0, 0)),
        ('data', '2'),
        ('metrics', (2, 0, 0)),
        ('end', None),
    ]
    # Refused twice, and once more on the way to signing in again
    assert Counter(browser.opened) == {0: 1, 25: 4}


def test_a_session_refused_on_every_next_page_is_rebuilt_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], ['2'], ['3'], ['4'])
    for number in (0, 1, 2):
        # A page refused twice, then served
        browser.guest_openings |= {2 + 3 * number, 3 + 3 * number}

    events = _search(monkeypatch, browser, limit=4)

    assert _data(events) == ['1', '2', '3']
    assert browser.opened == [0, 25, 25, 25, 50, 50, 50, 75, 75]
    assert events[-1] == ('end', None)


@pytest.fixture
def _milan(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = LocationCache()
    cache.put('Milan', PickedLocation(geo_id='103350119', label='Milan, Lombardy, Italy'))
    monkeypatch.setattr(authenticated_strategy, 'LOCATION_CACHE', cache)


@pytest.mark.usefixtures('_milan')
def test_a_search_under_another_location_is_opened_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ResultsBrowser(['1'], labels=['Rome', 'Milan'])

    assert _search(monkeypatch, browser, limit=1, location='Milan') == [
        ('begin', 'Milan'),
        ('data', '1'),
        ('metrics', (1, 0, 0)),
        ('end', None),
    ]
    assert browser.opened == [0, 0]


@pytest.mark.usefixtures('_milan')
def test_a_search_under_another_location_twice_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1'], labels=['Rome', 'Rome'])

    assert _search(monkeypatch, browser, limit=1, location='Milan') == [('end', None)]
    assert browser.opened == [0, 0]


class Tab(FakePage):
    """A tab beside the results, such as one an apply link left behind."""

    def __init__(self, results: FakePage, url: str, closing_error: Error | None = None) -> None:
        super().__init__()
        self.url = url
        self.context = results.context
        self.context.tabs.append(self)
        self.closing_error = closing_error

    async def close(self) -> None:
        if self.closing_error is not None:
            raise self.closing_error
        self.closed = True
        self.context.tabs.remove(self)


def test_tabs_left_open_beside_the_results_are_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1'])
    apply = Tab(browser, 'https://example.com/apply')
    other = Tab(browser, 'about:blank')

    assert _data(_search(monkeypatch, browser, limit=1)) == ['1']
    assert browser.context.pages == [browser]
    assert apply.closed
    assert other.closed
    assert not browser.closed


def test_tabs_that_cannot_be_closed_cost_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ResultsBrowser(['1'])
    stuck = Tab(browser, 'https://example.com/apply', Error('Target page has been closed'))
    apply = Tab(browser, 'https://example.com/apply')

    events = _search(monkeypatch, browser, limit=1)

    assert _data(events) == ['1']
    assert [name for name, _value in events if name == 'error'] == []
    assert browser.context.pages == [browser, stuck]
    assert apply.closed
    assert not browser.closed
