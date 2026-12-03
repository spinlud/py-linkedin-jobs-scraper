"""A location name resolved through the search page's picker, as a person's browser operates it."""

from __future__ import annotations

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import EventBegin, EventData, Events
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils import location_picker
from linkedin_jobs_scraper.utils.location_picker import LocationCache

from .events import RecordedEvent, record_events
from .fake_linkedin import FakeLinkedin

PICKER_PAGE = '/jobs/search-results/?keywords=jobs'
GERMANY_SEARCH = '/jobs/search-results/?keywords=engineer&geoId=101282230&start=0'


@pytest.fixture(autouse=True)
def _empty_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(authenticated_strategy, 'LOCATION_CACHE', LocationCache())


def _search(location: str) -> list[RecordedEvent]:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)
    scraper.run(Query(query='engineer', options=QueryOptions(locations=[location], limit=1)))
    return events


def _searched(linkedin: FakeLinkedin) -> list[str]:
    """The search pages opened and the suggestions asked for, in order"""
    return [
        path
        for path in linkedin.requested
        if path.startswith(('/jobs/search-results/', '/fake/locations'))
    ]


def _assert_germany_searched(events: list[RecordedEvent], pace: float = 0.2) -> None:
    begin = EventBegin(total=99, total_capped=True, location='Germany', resolved_location='Germany')
    assert events[0] == (Events.BEGIN, begin)
    data = [value for event, value in events if event == Events.DATA]
    assert [
        (d.job_id, d.location, d.resolved_location) for d in data if isinstance(d, EventData)
    ] == [('4438239210', 'Germany', 'Germany')]
    assert [
        value['pace']
        for event, value in events
        if event == Events.METRICS and isinstance(value, dict)
    ] == [pace]
    assert events[-1] == (Events.END, None)


def test_a_location_name_is_searched_by_its_first_suggestion(linkedin: FakeLinkedin) -> None:
    events = _search('Germany')

    _assert_germany_searched(events)
    assert _searched(linkedin) == [PICKER_PAGE, '/fake/locations?q=Germany', GERMANY_SEARCH]


def test_a_lost_click_on_the_location_control_is_given_one_more(linkedin: FakeLinkedin) -> None:
    linkedin.picker_ignored_clicks = 1

    events = _search('Germany')

    _assert_germany_searched(events)
    assert _searched(linkedin) == [PICKER_PAGE, '/fake/locations?q=Germany', GERMANY_SEARCH]


def test_a_textbox_left_holding_part_of_its_location_is_typed_into_again(
    linkedin: FakeLinkedin,
) -> None:
    linkedin.picker_corrupt_clear_once = True

    events = _search('Germany')

    _assert_germany_searched(events)
    searched = _searched(linkedin)
    # What the first clear left in the textbox, "Ital", is never searched for
    assert searched[0] == PICKER_PAGE
    assert searched[-2:] == ['/fake/locations?q=Germany', GERMANY_SEARCH]
    assert searched.count(PICKER_PAGE) == 1
    assert [path for path in searched if 'geoId' in path] == [GERMANY_SEARCH]


def test_slow_suggestions_are_waited_for(linkedin: FakeLinkedin) -> None:
    linkedin.picker_delay = 2

    events = _search('Germany')

    _assert_germany_searched(events)
    assert _searched(linkedin) == [PICKER_PAGE, '/fake/locations?q=Germany', GERMANY_SEARCH]


def test_a_name_with_no_suggestion_is_skipped_without_a_reload(linkedin: FakeLinkedin) -> None:
    events = _search('Atlantis')

    assert events == [(Events.END, None)]
    assert _searched(linkedin) == [PICKER_PAGE, '/fake/locations?q=Atlantis']


def test_throttled_suggestions_slow_the_run_and_reload_the_picker(linkedin: FakeLinkedin) -> None:
    linkedin.picker_throttled_once = True

    events = _search('Germany')

    _assert_germany_searched(events, pace=0.4)
    assert _searched(linkedin) == [
        PICKER_PAGE,
        '/fake/locations?q=Germany',
        PICKER_PAGE,
        '/fake/locations?q=Germany',
        GERMANY_SEARCH,
    ]


def test_a_picker_that_never_opens_gets_its_page_reloaded_once(
    linkedin: FakeLinkedin, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Shorter than the default, to keep the test within its time
    monkeypatch.setattr(location_picker, 'OPEN_ATTEMPT_TIMEOUTS', (1, 2))
    linkedin.picker_fail_loads = 1

    events = _search('Germany')

    _assert_germany_searched(events)
    assert _searched(linkedin) == [
        PICKER_PAGE,
        PICKER_PAGE,
        '/fake/locations?q=Germany',
        GERMANY_SEARCH,
    ]
