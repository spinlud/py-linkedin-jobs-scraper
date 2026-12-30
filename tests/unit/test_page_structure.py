"""When a run concludes that LinkedIn's page structure changed, and when it must not."""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
from copy import copy
from functools import partial
from urllib.parse import parse_qs, urlsplit

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventMetrics, Events
from linkedin_jobs_scraper.exceptions import PageStructureError
from linkedin_jobs_scraper.query import Location, Query, QueryOptions
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy, authenticated_strategy
from linkedin_jobs_scraper.strategies.authenticated_strategy import (
    GET_JOB_IDS_SCRIPT,
    JOB_CARD_KEY_PREFIX,
    MAX_CONSECUTIVE_JOB_FAILURES,
    PAGINATION_SIZE,
    RESULTS_TOTAL_TEXT_SCRIPT,
    Selectors,
)
from linkedin_jobs_scraper.utils.browser import Error
from linkedin_jobs_scraper.utils.job_record import RawJobDetails, RawJobRecord
from tests.unit.test_job_events import FakePage, _scraper
from tests.unit.test_job_record import EASY_APPLY_PROMOTED

main_module = importlib.import_module('linkedin_jobs_scraper.cli.main')

CARD_ID = re.compile(rf'{JOB_CARD_KEY_PREFIX}(\d+)')


class StructurePage(FakePage):
    """
    A signed-in results page serving result_pages, one list of ids per page of results

    Each job behaves as jobs names it, and is served whole when it is not named:
    - 'card-timeout': its card never renders
    - 'missing': its card leaves the list
    - 'raise': reading its card fails
    - 'promoted': its card says it is promoted
    - 'panel-promoted': only its details say it is promoted
    - 'details-timeout': its details never render
    - 'throttled': its details never render, and LinkedIn refuses a request each time they
      are asked for
    - 'lost-once': LinkedIn clears the session the first time its details are asked for, and they
      render once a session is back

    Each navigation loads a new document, with a time origin of its own and an empty resource
    timing buffer. With timings_readable False the buffer cannot be read.
    """

    def __init__(
        self,
        result_pages: list[list[str]],
        jobs: dict[str, str] | None = None,
        total: str = '99+ results',
        result_cards: bool = False,
    ) -> None:
        super().__init__()
        self.result_pages = result_pages
        self.jobs = jobs or {}
        self.total = total
        self.result_cards = result_cards
        self.guest = False
        self.status: int | None = None
        self.refused = 0
        self.time_origin = 1.0
        self.timings_readable = True
        self.lost: set[str] = set()

    def navigate(self, url: str) -> None:
        super().navigate(url)
        self.time_origin += 1
        self.refused = 0

    def job_ids(self) -> list[str]:
        start = int(parse_qs(urlsplit(self.url).query).get('start', ['0'])[0])
        return self.result_pages[min(start // PAGINATION_SIZE, len(self.result_pages) - 1)]

    def answer(self, script: str, arg: object) -> object:
        if script == GET_JOB_IDS_SCRIPT:
            return self.job_ids()
        if script == RESULTS_TOTAL_TEXT_SCRIPT:
            return self.total
        if 'querySelectorAll(selector).length' in script:
            return len(self.job_ids())
        if arg == Selectors.result_cards:
            return self.result_cards
        if '!document.querySelector(appShell) &&' in script:
            return self.guest
        if 'performance.timeOrigin' in script:
            return [self.time_origin, self.refused] if self.timings_readable else None
        if 'navigation.responseStatus : null;' in script:
            return self.status
        if "'rendered'" in script:
            assert isinstance(arg, str)
            match = CARD_ID.search(arg)
            assert match
            return {'card-timeout': 'pending', 'missing': 'missing'}.get(
                self.jobs.get(match[1], ''), 'rendered'
            )
        return super().answer(script, arg)

    def read_card(self, job_id: str) -> RawJobRecord:
        behaviour = self.jobs.get(job_id)
        if behaviour == 'raise':
            raise Error('Execution context was destroyed')
        if behaviour == 'promoted':
            return {**EASY_APPLY_PROMOTED, 'job_id': job_id}
        return super().read_card(job_id)

    def read_details(self, job_id: str) -> RawJobDetails:
        behaviour = self.jobs.get(job_id)
        if behaviour == 'details-timeout':
            return self.no_details()
        if behaviour == 'throttled':
            self.refused += 1
            return self.no_details()
        if behaviour == 'lost-once':
            if job_id not in self.lost:
                self.lost.add(job_id)
                self.context.cookie_jar.clear()
            if 'li_at' not in self.context.cookie_jar:
                return self.no_details()
        details = super().read_details(job_id)
        if behaviour == 'panel-promoted':
            details['top_texts'].append('Promoted by hirer · Responses managed off LinkedIn')
        return details

    @staticmethod
    def no_details() -> RawJobDetails:
        # Read as details that never rendered: the description and the top card are empty
        return {
            'job_id': '',
            'top_texts': [],
            'anchors': [],
            'button_labels': [],
            'image_labels': [],
            'company_img': '',
            'description_text': '',
            'description_html': '',
            'about_texts': [],
            'company_texts': [],
            'company_description_text': '',
            'people_settled': True,
            'people_groups': [],
        }


class Search:
    """A search over a page, recording the events it emits"""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        page: StructurePage,
        limit: int = 10,
        page_offset: int = 0,
    ) -> None:
        monkeypatch.setattr(Config, 'LI_RM_COOKIE', None)
        monkeypatch.setattr(Config, 'LI_BCOOKIE', None)
        self.scraper = _scraper(monkeypatch, page)
        self.events: list[Events] = []
        self.metrics: list[EventMetrics] = []

        for event in Events:
            if event in (Events.END, Events.INVALID_SESSION):
                self.scraper.on(event, partial(self.events.append, event))
            else:
                self.scraper.on(event, partial(self.record, event))

        self.query = Query(
            query='engineer',
            options=QueryOptions(
                locations=['103350119'],
                limit=limit,
                page_offset=page_offset,
                skip_promoted_jobs=True,
            ),
        )

    def record(self, event: Events, value: object) -> None:
        self.events.append(event)
        if isinstance(value, EventMetrics):
            # The run updates its metrics in place after reporting them
            self.metrics.append(copy(value))

    def run(self) -> None:
        self.scraper.run(self.query)


def _ids(prefix: str, count: int) -> list[str]:
    return [f'{prefix}{index}' for index in range(count)]


# --- jobs failing in a row -------------------------------------------------


@pytest.mark.parametrize('failure', ['card-timeout', 'details-timeout', 'raise'])
def test_jobs_failing_in_a_row_across_pages_fail_the_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    # Three jobs on the first page, so the streak goes on over the second
    first, second = _ids('100', 3), _ids('200', 3)
    search = Search(
        monkeypatch, StructurePage([first, second], dict.fromkeys(first + second, failure))
    )

    with (
        caplog.at_level(logging.DEBUG, logger=Config.LOGGER_NAMESPACE),
        pytest.raises(PageStructureError, match=f'{MAX_CONSECUTIVE_JOB_FAILURES} jobs in a row'),
    ):
        search.run()

    # An ERROR for each job that raised, and none for the run itself
    errors = MAX_CONSECUTIVE_JOB_FAILURES if failure == 'raise' else 0
    assert search.events.count(Events.ERROR) == errors
    assert Events.END not in search.events
    assert [metrics.failed for metrics in search.metrics] == [3]
    # What the page looked like is logged, for whoever reports the change
    assert 'page state' in caplog.text


@pytest.mark.parametrize('passed_over', ['missing', 'promoted'])
def test_jobs_passed_over_do_not_add_to_the_streak(
    monkeypatch: pytest.MonkeyPatch, passed_over: str
) -> None:
    failing, others = _ids('100', MAX_CONSECUTIVE_JOB_FAILURES - 1), _ids('200', 5)
    jobs = dict.fromkeys(failing, 'details-timeout') | dict.fromkeys(others, passed_over)
    search = Search(monkeypatch, StructurePage([failing + others], jobs))

    search.run()

    assert search.events[-1] is Events.END
    assert search.metrics[0].failed == MAX_CONSECUTIVE_JOB_FAILURES - 1


def test_a_job_already_processed_does_not_add_to_the_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = _ids('100', MAX_CONSECUTIVE_JOB_FAILURES - 1)
    page = StructurePage([['1', *failing], ['1', '2']], dict.fromkeys(failing, 'details-timeout'))
    search = Search(monkeypatch, page, limit=2)

    search.run()

    assert search.events.count(Events.DATA) == 2
    assert search.events[-1] is Events.END


def test_a_processed_job_ends_the_streak(monkeypatch: pytest.MonkeyPatch) -> None:
    before, after = _ids('100', 4), _ids('200', 4)
    jobs = dict.fromkeys(before + after, 'details-timeout')
    search = Search(monkeypatch, StructurePage([[*before, '1', *after]], jobs))

    search.run()

    assert search.events[-1] is Events.END
    assert search.metrics[0].processed == 1
    assert search.metrics[0].failed == 8


def test_a_job_skipped_on_its_details_ends_the_streak(monkeypatch: pytest.MonkeyPatch) -> None:
    before, after = _ids('100', 4), _ids('200', 4)
    jobs = dict.fromkeys(before + after, 'details-timeout') | {'1': 'panel-promoted'}
    search = Search(monkeypatch, StructurePage([[*before, '1', *after]], jobs))

    search.run()

    assert search.events[-1] is Events.END
    assert search.metrics[0].skipped == 1
    assert search.metrics[0].failed == 8


def test_jobs_failing_while_linkedin_refuses_requests_do_not_add_to_the_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttled = _ids('100', 2 * MAX_CONSECUTIVE_JOB_FAILURES)
    search = Search(monkeypatch, StructurePage([throttled], dict.fromkeys(throttled, 'throttled')))

    search.run()

    assert search.events[-1] is Events.END
    assert search.metrics[0].failed == len(throttled)
    assert search.metrics[0].throttled > 0


def test_a_lost_session_neither_adds_to_the_streak_nor_survives_its_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The page is opened again once the session is rebuilt, and its failing jobs fail again
    failing = _ids('100', MAX_CONSECUTIVE_JOB_FAILURES - 1)
    jobs = dict.fromkeys(failing, 'details-timeout') | {'1': 'lost-once'}
    search = Search(monkeypatch, StructurePage([[*failing, '1']], jobs), limit=1)

    search.run()

    assert search.events[-1] is Events.END
    assert search.events.count(Events.DATA) == 1


@pytest.mark.parametrize('promoted', ['promoted', 'panel-promoted'])
def test_a_job_skipped_before_the_session_was_lost_is_counted_once(
    monkeypatch: pytest.MonkeyPatch, promoted: str
) -> None:
    page = StructurePage([['1', '2']], {'1': promoted, '2': 'lost-once'})
    search = Search(monkeypatch, page, limit=1)

    search.run()

    assert page.lost == {'2'}
    assert search.events.count(Events.DATA) == 1
    assert [metrics.skipped for metrics in search.metrics] == [1]


# --- a page of cards whose ids cannot be read ------------------------------


def test_cards_without_an_id_fail_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    search = Search(monkeypatch, StructurePage([[]], total='', result_cards=True))

    with pytest.raises(PageStructureError, match='no job id could be read'):
        search.run()

    assert search.events == [Events.BEGIN]


def test_a_first_page_reporting_results_without_an_id_fails_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search = Search(monkeypatch, StructurePage([[]], total='99+ results'))

    with pytest.raises(PageStructureError, match='no job id could be read'):
        search.run()

    assert search.events == [Events.BEGIN]


@pytest.mark.parametrize('total', ['0 results', ''])
def test_a_search_matching_nothing_ends_cleanly(
    monkeypatch: pytest.MonkeyPatch, total: str
) -> None:
    search = Search(monkeypatch, StructurePage([[]], total=total))

    search.run()

    assert search.events == [Events.BEGIN, Events.END]


def test_a_page_offset_past_the_end_of_the_results_ends_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search = Search(monkeypatch, StructurePage([[]], total='99+ results'), page_offset=3)

    search.run()

    assert search.events == [Events.BEGIN, Events.END]


@pytest.mark.parametrize('state', ['guest', 'throttled'])
def test_cards_on_a_page_that_is_not_served_to_the_account_end_cleanly(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    page = StructurePage([[]], result_cards=True)
    search = Search(monkeypatch, page)
    page.guest = state == 'guest'
    page.status = 429 if state == 'throttled' else None

    search.run()

    assert search.events == [Events.BEGIN, Events.END]


async def _answer(value: bool) -> bool:
    return value


@pytest.mark.parametrize('state', ['session-lost', 'off-linkedin'])
def test_cards_on_a_page_without_a_session_are_not_judged(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    monkeypatch.setattr(
        AuthenticatedStrategy, '_is_session_lost', lambda _page: _answer(state == 'session-lost')
    )
    monkeypatch.setattr(
        authenticated_strategy, 'is_on_linkedin', lambda _page: _answer(state != 'off-linkedin')
    )
    page = StructurePage([[]], result_cards=True)

    asyncio.run(AuthenticatedStrategy._require_readable_cards(page, '[tag]', [], 0, 99))  # type: ignore[arg-type]  # a fake page


# --- the CLI ---------------------------------------------------------------


def test_the_cli_reports_a_changed_page_once_and_exits_with_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    search = Search(monkeypatch, StructurePage([[]], total='', result_cards=True))
    monkeypatch.setattr(main_module, 'LinkedinScraper', lambda **_kwargs: search.scraper)

    exit_code = main_module.main(['jobs', 'engineer', '--geo-id', '103350119', '--no-color'])
    captured = capsys.readouterr()

    assert exit_code == 1
    # No ERROR event reported it before the run ended
    assert '❌' not in captured.err
    assert [line for line in captured.err.splitlines() if line.startswith('error:')] == [
        "error: LinkedIn's page structure may have changed, so this version of the scraper "
        'cannot read it: the results page shows jobs but no job id could be read'
    ]


# --- what LinkedIn refused, on each document -------------------------------


def test_a_refused_first_job_of_the_run_does_not_add_to_the_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = _ids('100', MAX_CONSECUTIVE_JOB_FAILURES - 1)
    jobs = dict.fromkeys(failing, 'details-timeout') | {'1': 'throttled'}
    search = Search(monkeypatch, StructurePage([['1', *failing]], jobs))

    search.run()

    assert search.events[-1] is Events.END
    assert search.metrics[0].failed == MAX_CONSECUTIVE_JOB_FAILURES


def test_a_refused_first_job_of_the_next_page_does_not_add_to_the_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = _ids('100', MAX_CONSECUTIVE_JOB_FAILURES - 1)
    jobs = dict.fromkeys(failing, 'details-timeout') | {'1': 'throttled'}
    search = Search(monkeypatch, StructurePage([failing, ['1']], jobs))

    search.run()

    assert search.events[-1] is Events.END
    assert [metrics.failed for metrics in search.metrics] == [4, 5]


def test_jobs_failing_where_refusals_cannot_be_read_do_not_add_to_the_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = _ids('100', 2 * MAX_CONSECUTIVE_JOB_FAILURES)
    page = StructurePage([failing], dict.fromkeys(failing, 'details-timeout'))
    page.timings_readable = False
    search = Search(monkeypatch, page)

    search.run()

    assert search.events[-1] is Events.END
    assert search.metrics[0].failed == len(failing)


def test_a_changed_page_ends_every_location_and_query_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search = Search(monkeypatch, StructurePage([[]], total='', result_cards=True))
    locations: list[str | Location] = ['103350119', '101165590']
    queries = [
        Query(query=query, options=QueryOptions(locations=locations, limit=10))
        for query in ('engineer', 'designer')
    ]

    with pytest.raises(PageStructureError):
        search.scraper.run(queries)

    assert search.events == [Events.BEGIN]
