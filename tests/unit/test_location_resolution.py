"""How a location name is resolved through the picker, and how LinkedinScraper.run reports one
the strategy could not resolve."""

from __future__ import annotations

import asyncio
import importlib
import logging
from urllib.parse import parse_qs, urlparse

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import Events
from linkedin_jobs_scraper.exceptions import InvalidCookieException, LocationResolutionError
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy, authenticated_strategy
from linkedin_jobs_scraper.utils import location_picker
from linkedin_jobs_scraper.utils.browser import Error
from linkedin_jobs_scraper.utils.browser_errors import BrowserClosedError
from linkedin_jobs_scraper.utils.location_picker import (
    AUTOCOMPLETE_ORIGIN,
    LocationCache,
    LocationPickerError,
    LocationSelectors,
    PickedLocation,
)
from linkedin_jobs_scraper.utils.page_script import PageAnswerError
from tests.unit.test_job_events import FakePage, fake_browser, install_fake_clock
from tests.unit.test_job_events import _scraper as _job_scraper

scraper_module = importlib.import_module('linkedin_jobs_scraper.linkedin_scraper')

LOCATION = 'Nowhere Town'


class FakeStrategy:
    def __init__(self, failure: bool, picked: PickedLocation | None = None) -> None:
        self.failure = failure
        self.picked = picked
        self.resolved: list[str] = []
        self.runs: list[str] = []
        self.expected_locations: list[str] = []

    def start_run(self) -> None:
        pass

    async def resolve_location(self, _page: object, _tag: str, name: str) -> PickedLocation | None:
        self.resolved.append(name)
        if self.failure:
            raise LocationResolutionError(f'Could not operate the location picker for {name!r}')
        return self.picked

    async def run(
        self,
        _page: object,
        search_url: str,
        _query: object,
        _location: str,
        _page_offset: int,
        expected_location: str = '',
    ) -> None:
        self.runs.append(search_url)
        self.expected_locations.append(expected_location)


def _scraper(monkeypatch: pytest.MonkeyPatch, strategy: FakeStrategy) -> LinkedinScraper:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(FakePage()))
    scraper = LinkedinScraper()
    monkeypatch.setattr(scraper, '_strategy', strategy)
    return scraper


def _run(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: bool,
    location: str | None = LOCATION,
    picked: PickedLocation | None = None,
) -> tuple[str, FakeStrategy]:
    caplog.set_level(logging.WARNING, logger=Config.LOGGER_NAMESPACE)
    strategy = FakeStrategy(failure, picked)
    scraper = _scraper(monkeypatch, strategy)
    if location is None:
        scraper.run(Query(query='engineer'))
    else:
        scraper.run(Query(query='engineer', options=QueryOptions(locations=[location], limit=1)))
    return caplog.text, strategy


def test_no_match_is_reported_as_no_match(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    text, strategy = _run(monkeypatch, caplog, failure=False)

    assert f'Location {LOCATION!r} matches no LinkedIn location, skip' in text
    assert strategy.runs == []


def test_picker_failure_is_not_reported_as_no_match(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    text, strategy = _run(monkeypatch, caplog, failure=True)

    assert 'matches no LinkedIn location' not in text
    assert f'Could not resolve location {LOCATION!r}' in text
    assert 'Could not operate the location picker' in text
    assert strategy.runs == []


@pytest.mark.parametrize('location', ['Remote', 'remote', ' REMOTE '])
def test_remote_as_a_location_points_at_the_workplace_filter(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, location: str
) -> None:
    text, strategy = _run(monkeypatch, caplog, failure=False, location=location)

    assert f'Location {location!r} matches no LinkedIn location' in text
    assert 'OnSiteOrRemoteFilters.REMOTE' in text
    assert '--workplace remote' in text
    assert strategy.runs == []


def test_other_names_get_no_workplace_hint(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    text, _ = _run(monkeypatch, caplog, failure=False)

    assert '--workplace' not in text


@pytest.mark.parametrize('location', ['Worldwide', ' worldwide '])
def test_worldwide_is_skipped_without_the_picker(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, location: str
) -> None:
    text, strategy = _run(monkeypatch, caplog, failure=False, location=location)

    assert 'no longer offers a worldwide search' in text
    assert "account's current location" in text
    assert strategy.resolved == []
    assert strategy.runs == []


def test_no_location_searches_the_account_location(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _, strategy = _run(monkeypatch, caplog, failure=False, location=None)

    assert len(strategy.runs) == 1
    assert 'geoId' not in parse_qs(urlparse(strategy.runs[0]).query)
    assert strategy.expected_locations == ['']


def test_options_without_locations_search_the_account_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = FakeStrategy(failure=False)

    _scraper(monkeypatch, strategy).run(Query(query='engineer'), QueryOptions(limit=5))

    assert len(strategy.runs) == 1
    assert 'geoId' not in parse_qs(urlparse(strategy.runs[0]).query)
    assert strategy.expected_locations == ['']


def test_options_locations_reach_a_query_without_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    strategy = FakeStrategy(failure=False)

    _scraper(monkeypatch, strategy).run(
        Query(query='engineer'), QueryOptions(locations=['103350119'])
    )

    assert [parse_qs(urlparse(url).query)['geoId'] for url in strategy.runs] == [['103350119']]


def test_a_picked_location_is_expected_on_the_results_page(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    picked = PickedLocation(geo_id='90000084', label='San Francisco Bay Area')
    _, strategy = _run(monkeypatch, caplog, failure=False, location='San Franci', picked=picked)

    assert parse_qs(urlparse(strategy.runs[0]).query)['geoId'] == ['90000084']
    assert strategy.expected_locations == ['San Francisco Bay Area']


def test_a_geo_id_sets_no_expectation(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _, strategy = _run(monkeypatch, caplog, failure=False, location='103350119')

    assert strategy.expected_locations == ['']


GERMANY = PickedLocation(geo_id='101282230', label='Germany')


def _suggestion(origin: str, picked: PickedLocation) -> dict[str, str]:
    href = f'https://www.linkedin.com/jobs/search-results/?origin={origin}&geoId={picked.geo_id}'
    return {'href': href, 'text': picked.label}


# What the list shows once 'Germany' is typed
TYPED = [_suggestion(AUTOCOMPLETE_ORIGIN, GERMANY)]
# What it shows before anything is typed: recent locations, never a match
UNTYPED = [_suggestion('JOB_SEARCH_PAGE_LOCATION_HISTORY', GERMANY)]


class PickerLocator:
    def __init__(self, page: PickerPage, selector: str) -> None:
        self.page = page
        self.selector = selector

    @property
    def first(self) -> PickerLocator:
        return self

    async def click(self, timeout: float) -> None:
        page = self.page
        page.clicks.append((self.selector, timeout))
        if page.click_errors:
            error = page.click_errors.pop(0)
            page.closed = 'closed' in str(error)
            raise error
        if self.selector != LocationSelectors.control:
            return
        if page.lost_clicks:
            page.lost_clicks -= 1
        else:
            page.is_open = True


class PickerPage:
    """A search page whose location picker opens on a click on its control, unless the click is
    lost. Its textbox shows what is typed, or the next of `shown`, and its list `suggestions`.
    Each read of the picker answers the next of `answers` first, raising it if it is an error."""

    def __init__(
        self,
        suggestions: object = TYPED,
        lost_clicks: int = 0,
        is_open: bool = False,
        shown: tuple[str, ...] = (),
        answers: tuple[object, ...] = (),
        click_errors: tuple[Exception, ...] = (),
        has_control: bool = True,
    ) -> None:
        self.suggestions = suggestions
        self.has_control = has_control
        self.lost_clicks = lost_clicks
        self.is_open = is_open
        self.shown = list(shown)
        self.answers = list(answers)
        self.click_errors = list(click_errors)
        self.text = 'Italy'
        self.closed = False
        self.keyboard = self
        # Each click, by the selector clicked and its timeout in milliseconds
        self.clicks: list[tuple[str, float]] = []
        self.keys: list[str] = []

    def locator(self, selector: str) -> PickerLocator:
        return PickerLocator(self, selector)

    def is_closed(self) -> bool:
        return self.closed

    async def press(self, key: str) -> None:
        self.keys.append(key)

    async def type(self, text: str) -> None:
        self.keys.append(text)
        self.text = self.shown.pop(0) if self.shown else text

    async def evaluate(self, script: str, arg: object = None) -> object:
        if script == location_picker.IS_PRESENT_SCRIPT:
            return (arg == LocationSelectors.control and self.has_control) or (
                arg == LocationSelectors.text_editor and self.is_open
            )
        assert script == location_picker.READ_PICKER_STATE_SCRIPT
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                self.closed = 'closed' in str(answer)
                raise answer
            return answer
        return {
            'editor_text': f'{self.text}\n' if self.is_open else None,
            'suggestions': self.suggestions if self.is_open else None,
        }

    @property
    def control_clicks(self) -> list[float]:
        return [
            timeout for selector, timeout in self.clicks if selector == LocationSelectors.control
        ]

    @property
    def editor_clicks(self) -> int:
        return sum(selector == LocationSelectors.text_editor for selector, _ in self.clicks)


def _pick(
    monkeypatch: pytest.MonkeyPatch, page: PickerPage, name: str = 'Germany'
) -> PickedLocation | None:
    install_fake_clock(monkeypatch)
    return asyncio.run(location_picker.pick_location(page, name))  # type: ignore[arg-type]  # a fake page


def test_the_first_typed_suggestion_is_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage()

    assert _pick(monkeypatch, page) == GERMANY
    assert page.control_clicks == [5000]
    assert page.keys == ['ControlOrMeta+a', 'Backspace', 'Germany']


def test_a_lost_click_gets_one_more_with_the_rest_of_the_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = PickerPage(lost_clicks=1)

    assert _pick(monkeypatch, page) == GERMANY
    assert page.control_clicks == [5000, 10000]


def test_two_lost_clicks_fail_within_the_control_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = install_fake_clock(monkeypatch)
    page = PickerPage(lost_clicks=2)

    with pytest.raises(LocationPickerError, match='textbox never appeared'):
        asyncio.run(location_picker.pick_location(page, 'Germany'))  # type: ignore[arg-type]  # a fake page

    assert page.control_clicks == [5000, 10000]
    assert clock.now <= location_picker.CONTROL_TIMEOUT + location_picker.POLL_INTERVAL
    assert page.keys == []


def test_an_open_picker_is_not_clicked_shut(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage(is_open=True)

    assert _pick(monkeypatch, page) == GERMANY
    assert page.control_clicks == []


def test_a_click_that_fails_gets_one_more(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage(click_errors=(Error('Element is not attached to the DOM'),))

    assert _pick(monkeypatch, page) == GERMANY
    assert len(page.control_clicks) == 2


def test_a_click_on_a_closed_page_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage(click_errors=(Error('Target page has been closed'),))

    with pytest.raises(Error, match='closed'):
        _pick(monkeypatch, page)
    assert len(page.control_clicks) == 1


@pytest.mark.parametrize('name', ['', '   ', '\n\t'])
def test_an_empty_name_is_a_picker_failure(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    page = PickerPage()

    with pytest.raises(LocationPickerError, match='empty'):
        _pick(monkeypatch, page, name)
    assert page.clicks == []


def test_the_name_is_typed_with_its_whitespace_collapsed(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage()

    assert _pick(monkeypatch, page, '  Germany \n') == GERMANY
    assert page.keys[-1] == 'Germany'


def test_a_textbox_that_kept_part_of_its_text_is_typed_into_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = PickerPage(shown=('ItalGermany',))

    assert _pick(monkeypatch, page) == GERMANY
    assert page.editor_clicks == 2
    assert page.keys == ['ControlOrMeta+a', 'Backspace', 'Germany'] * 2


def test_a_textbox_that_never_shows_the_name_is_a_picker_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = PickerPage(shown=('ItalGermany', 'Germanyy'))

    with pytest.raises(LocationPickerError, match="'Germanyy' instead of 'Germany'"):
        _pick(monkeypatch, page)
    assert page.editor_clicks == 2


def test_a_list_not_on_the_page_is_a_picker_failure_not_no_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = PickerPage(suggestions=None)

    with pytest.raises(LocationPickerError, match='suggestions'):
        _pick(monkeypatch, page)


def test_suggestions_never_read_are_a_picker_failure_not_no_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_back = {'editor_text': 'Germany', 'suggestions': []}
    error = Error('Execution context was destroyed')
    page = PickerPage(answers=(read_back, *[error] * 100))

    with pytest.raises(LocationPickerError, match='suggestions'):
        _pick(monkeypatch, page)


def test_suggestions_beside_another_text_are_not_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    # The textbox shows the name when read back, then another text
    read_back = {'editor_text': 'Germany', 'suggestions': UNTYPED}
    page = PickerPage(shown=('Rome',), answers=(read_back,))

    with pytest.raises(LocationPickerError, match='suggestions'):
        _pick(monkeypatch, page)


def test_a_picker_read_wrong_for_a_moment_is_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    read_back = {'editor_text': 'Germany', 'suggestions': UNTYPED}
    page = PickerPage(answers=(read_back, {'editor_text': 1, 'suggestions': []}))

    assert _pick(monkeypatch, page) == GERMANY


READ_BACK = {'editor_text': 'Germany', 'suggestions': UNTYPED}
# The list just after typing, still the one from before it
STALE = {'editor_text': 'Germany', 'suggestions': UNTYPED}
UNMOUNTED = {'editor_text': 'Germany', 'suggestions': None}


def test_a_list_unmounted_for_a_moment_is_still_no_match(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage(suggestions=[], answers=(READ_BACK, STALE, UNMOUNTED))

    assert _pick(monkeypatch, page) is None


def test_a_list_unmounted_after_it_was_read_is_a_picker_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = PickerPage(suggestions=None, answers=(READ_BACK, STALE))

    with pytest.raises(LocationPickerError, match='suggestions'):
        _pick(monkeypatch, page)


def test_a_textbox_drifting_after_the_list_was_read_is_a_picker_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = PickerPage(shown=('Rome',), answers=(READ_BACK, STALE))

    with pytest.raises(LocationPickerError, match='suggestions'):
        _pick(monkeypatch, page)


def test_a_picker_read_wrong_until_the_end_is_a_picker_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    misread = {'editor_text': 1, 'suggestions': []}
    page = PickerPage(answers=(READ_BACK, STALE, *[misread] * 100))

    with pytest.raises(LocationPickerError, match='suggestions'):
        _pick(monkeypatch, page)


def test_a_page_closing_under_the_suggestions_ends_the_pick_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch)
    page = PickerPage(answers=(READ_BACK, STALE, Error('Target page has been closed')))

    with pytest.raises(Error, match='closed'):
        asyncio.run(location_picker.pick_location(page, 'Germany'))  # type: ignore[arg-type]  # a fake page
    assert clock.now < 1


def test_a_closed_page_is_not_waited_on_for_the_control(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = install_fake_clock(monkeypatch)
    page = PickerPage()
    page.closed = True

    with pytest.raises(LocationPickerError, match='control never appeared'):
        asyncio.run(location_picker.pick_location(page, 'Germany'))  # type: ignore[arg-type]  # a fake page
    assert clock.now == 0
    assert page.clicks == []


def test_an_open_picker_needs_no_control(monkeypatch: pytest.MonkeyPatch) -> None:
    page = PickerPage(is_open=True, has_control=False)

    assert _pick(monkeypatch, page) == GERMANY
    assert page.control_clicks == []


def test_an_empty_list_beside_the_name_is_no_match(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _pick(monkeypatch, PickerPage(suggestions=[])) is None


def test_suggestions_before_typing_are_no_match(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _pick(monkeypatch, PickerPage(suggestions=UNTYPED)) is None


def test_the_cache_keeps_a_match_under_its_normalized_name() -> None:
    cache = LocationCache()
    cache.put('Germany', GERMANY)

    assert cache.get(' germany ') == GERMANY
    assert cache.get('Italy') is None


SEARCH_URL = 'https://www.linkedin.com/jobs/search-results/?keywords=jobs'

# Two readings of the same document, the second with a request more refused
THROTTLED = ((1.0, 0), (1.0, 1))


class Resolution:
    """resolve_location on a page whose picker gives `outcomes` in turn, raising an error one,
    and whose refused requests read `readings` in turn, none refused once they run out."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        outcomes: tuple[object, ...],
        readings: tuple[tuple[float, int] | None, ...] = (),
        opened: tuple[bool | Exception, ...] = (),
    ) -> None:
        self.page = FakePage()
        self.scraper = _job_scraper(monkeypatch, self.page)
        self.outcomes = list(outcomes)
        self.readings = list(readings)
        self.opened = list(opened)
        self.opens: list[str] = []
        self.picks = 0

        async def emit(event: Events, *args: object) -> None:
            pass

        async def start(*_args: object) -> bool:
            return True

        async def open_results(
            _self: object, _page: object, _tag: str, url: str, _has_profile: bool
        ) -> bool:
            self.opens.append(url)
            answer = self.opened.pop(0) if self.opened else True
            if isinstance(answer, Exception):
                raise answer
            return answer

        async def count(_page: object) -> tuple[float, int] | None:
            return self.readings.pop(0) if self.readings else (9.0, 0)

        async def pick(_page: object, _name: str) -> PickedLocation | None:
            self.picks += 1
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            assert outcome is None or isinstance(outcome, PickedLocation)
            return outcome

        async def describe(*_args: object) -> str:
            return ''

        monkeypatch.setattr(authenticated_strategy, 'LOCATION_CACHE', LocationCache())
        monkeypatch.setattr(AuthenticatedStrategy, '_start', start)
        monkeypatch.setattr(AuthenticatedStrategy, '_open_results', open_results)
        monkeypatch.setattr(AuthenticatedStrategy, '_count_throttled_resources', count)
        monkeypatch.setattr(AuthenticatedStrategy, '_describe_page', describe)
        monkeypatch.setattr(authenticated_strategy, 'pick_location', pick)
        self.strategy = AuthenticatedStrategy(self.scraper, emit)

    def resolve(self, name: str = 'Germany') -> PickedLocation | None:
        return asyncio.run(self.strategy.resolve_location(self.page, '[tag]', name))  # type: ignore[arg-type]  # a fake page


def test_a_failed_picker_gets_its_page_reloaded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (LocationPickerError('never appeared'), GERMANY))

    assert resolution.resolve() == GERMANY
    assert resolution.opens == [SEARCH_URL, SEARCH_URL]
    # Remembered, so not asked again
    assert resolution.resolve() == GERMANY
    assert resolution.picks == 2


@pytest.mark.parametrize(
    'error',
    [PageAnswerError('suggestions: expected a list'), Error('Execution context was destroyed')],
)
def test_a_picker_read_wrong_gets_its_page_reloaded(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    resolution = Resolution(monkeypatch, (error, GERMANY))

    assert resolution.resolve() == GERMANY
    assert resolution.opens == [SEARCH_URL, SEARCH_URL]


def test_a_picker_failing_twice_is_a_resolution_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(
        monkeypatch,
        (LocationPickerError('never appeared'), PageAnswerError('editor_text: missing')),
    )

    with pytest.raises(LocationResolutionError, match='editor_text: missing'):
        resolution.resolve()
    assert resolution.opens == [SEARCH_URL, SEARCH_URL]


def test_a_page_failing_to_reload_is_a_resolution_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(
        monkeypatch, (LocationPickerError('never appeared'),), opened=(True, False)
    )

    with pytest.raises(LocationResolutionError, match='never rendered'):
        resolution.resolve()
    assert resolution.picks == 1


def test_no_match_is_neither_reloaded_nor_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (None, None))

    assert resolution.resolve() is None
    assert resolution.opens == [SEARCH_URL]
    assert resolution.resolve() is None
    assert resolution.picks == 2


def test_no_match_while_requests_were_refused_slows_down_and_reloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolution = Resolution(monkeypatch, (None, GERMANY), readings=THROTTLED)

    assert resolution.resolve() == GERMANY
    assert resolution.opens == [SEARCH_URL, SEARCH_URL]
    assert resolution.scraper.pacer.throttled_count == 1


def test_a_match_while_requests_were_refused_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (GERMANY,), readings=THROTTLED)

    assert resolution.resolve() == GERMANY
    assert resolution.opens == [SEARCH_URL]
    assert resolution.scraper.pacer.throttled_count == 1


def test_a_failed_picker_while_requests_were_refused_slows_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolution = Resolution(
        monkeypatch, (LocationPickerError('never appeared'), GERMANY), readings=THROTTLED
    )

    assert resolution.resolve() == GERMANY
    assert resolution.scraper.pacer.throttled_count == 1


@pytest.mark.parametrize('readings', [((1.0, 0), (2.0, 1)), (None, (1.0, 1)), ((1.0, 0), None)])
def test_refusals_not_counted_on_one_document_are_no_throttle(
    monkeypatch: pytest.MonkeyPatch, readings: tuple[tuple[float, int] | None, ...]
) -> None:
    resolution = Resolution(monkeypatch, (None,), readings=readings)

    assert resolution.resolve() is None
    assert resolution.opens == [SEARCH_URL]
    assert resolution.scraper.pacer.throttled_count == 0


def test_a_search_page_that_never_renders_is_not_reloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (), opened=(False,))

    with pytest.raises(LocationResolutionError, match='never rendered'):
        resolution.resolve()
    assert resolution.opens == [SEARCH_URL]
    assert resolution.picks == 0


def test_a_session_no_credential_can_replace_ends_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (), opened=(InvalidCookieException('refused'),))

    with pytest.raises(InvalidCookieException):
        resolution.resolve()
    assert resolution.picks == 0


def test_a_browser_closed_under_the_picker_is_not_reloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (Error('Target page has been closed'),))
    resolution.page.closed = True

    with pytest.raises(BrowserClosedError):
        resolution.resolve()
    assert resolution.opens == [SEARCH_URL]


def test_no_match_from_a_page_that_closed_ends_the_query(monkeypatch: pytest.MonkeyPatch) -> None:
    resolution = Resolution(monkeypatch, (None,))
    resolution.page.closed = True

    with pytest.raises(BrowserClosedError):
        resolution.resolve()
