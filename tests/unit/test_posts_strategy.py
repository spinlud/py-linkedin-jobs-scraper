"""What a search of posts refuses before opening a browser, and when it blames the page."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper.events import EventMetrics, Events
from linkedin_jobs_scraper.exceptions import PageStructureError
from linkedin_jobs_scraper.query import PostQuery, Query
from linkedin_jobs_scraper.strategies import (
    AuthenticatedStrategy,
    PostsStrategy,
    posts_strategy,
)
from linkedin_jobs_scraper.strategies.authenticated_strategy import ResourceReading, RunProgress
from linkedin_jobs_scraper.utils.browser_errors import BrowserClosedError
from tests.unit.test_job_events import FakePage, _scraper, install_fake_clock
from tests.unit.test_page_script import POST_CARD
from tests.unit.test_session_recovery import answer_false, answer_nothing, answer_true, describe


@pytest.mark.parametrize(
    'queries, message',
    [
        (None, 'queries is missing'),
        (Query(query='engineer'), 'instance of class PostQuery'),
        ([PostQuery('engineer'), PostQuery(' ')], 'search keywords'),
        ([PostQuery('engineer'), PostQuery('engineer', limit=-1)], 'limit'),
    ],
)
def test_every_query_is_checked_before_a_browser_opens(
    monkeypatch: pytest.MonkeyPatch, queries: list[PostQuery], message: str
) -> None:
    scraper = _scraper(monkeypatch, FakePage())
    started: list[str] = []

    async def run(_self: object, _page: object, _url: str, query: PostQuery) -> None:
        started.append(query.query)

    monkeypatch.setattr(PostsStrategy, 'run', run)

    with pytest.raises(ValueError, match=message):
        scraper.scrape_posts(queries)

    assert started == []


def test_scrape_posts_inside_an_event_loop_names_the_method_to_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scraper = _scraper(monkeypatch, FakePage())

    async def call() -> None:
        scraper.scrape_posts(PostQuery('engineer'))

    with pytest.raises(RuntimeError, match='scrape_posts_async'):
        asyncio.run(call())


def _require_keyed_cards(monkeypatch: pytest.MonkeyPatch, state: str | None) -> None:
    async def read_state(*_args: object) -> str | None:
        return state

    monkeypatch.setattr(PostsStrategy, '_read_results_state', read_state)
    monkeypatch.setattr(AuthenticatedStrategy, '_describe_page', describe)
    asyncio.run(PostsStrategy._require_keyed_cards(FakePage(), '[tag]'))  # type: ignore[arg-type]  # a fake page


def _sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(posts_strategy, 'is_on_linkedin', answer_true)
    for check in ('_is_session_lost', '_is_guest_page', '_is_throttled'):
        monkeypatch.setattr(AuthenticatedStrategy, check, answer_false)


def test_only_cards_on_the_page_blame_its_structure(monkeypatch: pytest.MonkeyPatch) -> None:
    _sign_in(monkeypatch)

    for state in (None, 'no-results'):
        _require_keyed_cards(monkeypatch, state)
    with pytest.raises(PageStructureError):
        _require_keyed_cards(monkeypatch, 'cards')


@pytest.mark.parametrize('check', ['_is_session_lost', '_is_guest_page', '_is_throttled'])
def test_a_page_refused_by_linkedin_is_not_judged(
    monkeypatch: pytest.MonkeyPatch, check: str
) -> None:
    _sign_in(monkeypatch)
    monkeypatch.setattr(AuthenticatedStrategy, check, answer_true)

    _require_keyed_cards(monkeypatch, 'cards')


def test_a_page_that_is_not_linkedin_s_is_not_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    _sign_in(monkeypatch)
    monkeypatch.setattr(posts_strategy, 'is_on_linkedin', answer_false)

    _require_keyed_cards(monkeypatch, 'cards')


def test_a_card_of_an_unknown_shape_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    scraper = _scraper(monkeypatch, FakePage())
    emitted: list[Events] = []

    async def emit(event: Events, *_args: object) -> None:
        emitted.append(event)

    strategy = PostsStrategy(AuthenticatedStrategy(scraper, emit))
    metrics = EventMetrics()
    cards: list[object] = [{**POST_CARD, 'sections': None}, 'card', POST_CARD]

    asyncio.run(
        strategy._deliver(
            FakePage(),  # type: ignore[arg-type]  # a fake page
            '[tag]',
            PostQuery('engineer'),
            cards,
            metrics,
            RunProgress(25),
        )
    )

    assert (metrics.failed, metrics.processed) == (2, 1)
    assert emitted == [Events.POST_DATA]


@pytest.mark.parametrize('cards', [None, []])
def test_cards_that_could_not_be_read_are_no_empty_search(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, cards: list[object] | None
) -> None:
    scraper = _scraper(monkeypatch, FakePage())
    emitted: list[Events] = []

    async def emit(event: Events, *_args: object) -> None:
        emitted.append(event)

    async def read_cards(*_args: object) -> list[object] | None:
        return cards

    _sign_in(monkeypatch)
    for step in ('_start', '_open_results'):
        monkeypatch.setattr(AuthenticatedStrategy, step, answer_true)
    monkeypatch.setattr(AuthenticatedStrategy, '_check_language', answer_nothing)
    monkeypatch.setattr(AuthenticatedStrategy, '_describe_page', describe)
    monkeypatch.setattr(PostsStrategy, '_read_results_state', answer_nothing)
    monkeypatch.setattr(PostsStrategy, '_read_settled_cards', read_cards)

    strategy = PostsStrategy(AuthenticatedStrategy(scraper, emit))
    asyncio.run(strategy.run(FakePage(), 'url', PostQuery('engineer')))  # type: ignore[arg-type]  # a fake page

    assert emitted == [Events.BEGIN]
    assert 'The posts could not be read' in caplog.text


class Search:
    """A search of posts whose scrolls find the cards given and nothing else, each followed by
    what the requests of the page came back with: refused, not, or None when that is unknown."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        refusals: list[bool | None],
        cards: list[object] | None = None,
        can_scroll: bool = True,
        can_read_again: bool = True,
    ) -> None:
        self.scrolls: list[bool] = []
        self.waits: list[float] = []
        self.opened_with: list[object] = []
        self.emitted: list[Events] = []
        self.metrics = EventMetrics()
        outcomes = iter(refusals)

        async def emit(event: Events, *args: object) -> None:
            self.emitted.append(event)
            if args and isinstance(args[0], EventMetrics):
                self.metrics = args[0]

        async def read_cards(*_args: object, **_kwargs: object) -> list[object] | None:
            if self.scrolls and not can_read_again:
                return None
            return [POST_CARD] if cards is None else cards

        async def scroll(_page: object, is_retry: bool) -> bool:
            self.scrolls.append(is_retry)
            return can_scroll

        async def observe(*_args: object) -> ResourceReading:
            return ResourceReading(None, next(outcomes))

        async def open_results(*args: object) -> bool:
            self.opened_with.append(args[-1])
            return True

        def backoff(step: float) -> float:
            self.waits.append(step)
            return step

        _sign_in(monkeypatch)
        self.strategy = PostsStrategy(
            AuthenticatedStrategy(_scraper(monkeypatch, FakePage()), emit)
        )
        monkeypatch.setattr(AuthenticatedStrategy, '_start', answer_true)
        monkeypatch.setattr(AuthenticatedStrategy, '_open_results', open_results)
        monkeypatch.setattr(AuthenticatedStrategy, '_check_language', answer_nothing)
        monkeypatch.setattr(AuthenticatedStrategy, '_count_throttled_resources', answer_nothing)
        monkeypatch.setattr(AuthenticatedStrategy, '_observe_resources', observe)
        monkeypatch.setattr(PostsStrategy, '_widen_resource_timings', answer_nothing)
        monkeypatch.setattr(PostsStrategy, '_read_results_state', answer_nothing)
        monkeypatch.setattr(PostsStrategy, '_read_settled_cards', read_cards)
        monkeypatch.setattr(PostsStrategy, '_scroll_to_end', scroll)
        monkeypatch.setattr(posts_strategy, 'jittered_backoff', backoff)

    def run(self, page: FakePage | None = None) -> None:
        asyncio.run(self.strategy.run(page or FakePage(), 'url', PostQuery('engineer')))  # type: ignore[arg-type]  # a fake page


@pytest.mark.parametrize(
    'refusals, reason',
    [
        ([False, False, False], 'the results have ended'),
        # What cannot be read is no empty scroll, and there is an end to it
        ([None, None, None], 'could not be read after 3 scrolls'),
        # Neither hides the other when they alternate
        ([None, False, None, False, None, False], 'the results have ended'),
        ([None, None, True, None, None, False, False, False], 'the results have ended'),
        ([False, True, False, True, False], 'the results have ended'),
        ([True, None, True, None, True, None, True], 'Raise slow_mo'),
    ],
)
def test_a_search_that_finds_nothing_new_always_ends(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refusals: list[bool | None],
    reason: str,
) -> None:
    caplog.set_level('INFO', 'li:scraper')
    search = Search(monkeypatch, refusals)

    search.run()

    assert len(search.scrolls) == len(refusals)
    # The page asks again only when the end of the list comes back into view
    assert search.scrolls == [False, *[True] * (len(refusals) - 1)]
    assert search.emitted.count(Events.POST_DATA) == 1
    assert reason in caplog.text


def test_results_that_cannot_be_scrolled_are_not_taken_for_their_end(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level('INFO', 'li:scraper')
    search = Search(monkeypatch, [False] * 3, can_scroll=False)

    search.run()

    assert 'could not be read after 3 scrolls' in caplog.text
    assert 'the results have ended' not in caplog.text


@pytest.mark.parametrize(
    'refusals, reason',
    [
        ([False] * 3, 'could not be read after 3 scrolls'),
        # A refusal is known whether or not the cards could be read
        ([True] * 4, 'Raise slow_mo'),
    ],
)
def test_cards_that_cannot_be_read_after_a_scroll_are_not_taken_for_the_end(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refusals: list[bool | None],
    reason: str,
) -> None:
    caplog.set_level('INFO', 'li:scraper')
    search = Search(monkeypatch, refusals, can_read_again=False)

    search.run()

    assert reason in caplog.text
    assert 'the results have ended' not in caplog.text


def test_each_refusal_in_a_row_is_waited_out_for_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    search = Search(monkeypatch, [True] * 4)

    search.run()

    assert search.waits == [5, 15, 45]


def test_a_card_that_cannot_be_read_is_tried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    search = Search(monkeypatch, [False] * 3, cards=[{**POST_CARD, 'sections': None}])

    search.run()

    assert search.metrics.failed == 1
    assert search.emitted == [Events.BEGIN, Events.METRICS]


@pytest.mark.parametrize('check', ['_is_session_lost', '_is_guest_page'])
def test_a_session_refused_again_and_again_ends_the_search(
    monkeypatch: pytest.MonkeyPatch, check: str
) -> None:
    search = Search(monkeypatch, [])
    monkeypatch.setattr(AuthenticatedStrategy, check, answer_true)

    search.run()

    # The first open and the two recoveries of the budget, each waiting for posts and not jobs
    assert search.opened_with == [PostsStrategy._wait_for_results] * 3
    assert search.emitted == [Events.BEGIN, Events.POST_DATA, Events.METRICS]


def test_a_browser_that_closes_ends_the_search_with_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = FakePage()
    page.closed = True

    with pytest.raises(BrowserClosedError):
        Search(monkeypatch, []).run(page)


def test_an_unlimited_search_delivers_500_posts_at_most() -> None:
    assert posts_strategy.MAX_POSTS_CEILING == 500


def _read_settled(
    monkeypatch: pytest.MonkeyPatch, readings: list[list[object]], refused: int
) -> tuple[list[object] | None, float]:
    """What is read off a page showing each reading in turn, the last one for good, when card A
    is known and the page has had refused requests refused; and the seconds it took"""
    clock = install_fake_clock(monkeypatch)
    monkeypatch.setattr(posts_strategy, 'monotonic', clock.monotonic)
    remaining = list(readings)

    async def read_cards(*_args: object) -> list[object]:
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    async def count(_page: object) -> tuple[float, int]:
        return (1.0, refused)

    monkeypatch.setattr(PostsStrategy, '_read_cards', read_cards)
    monkeypatch.setattr(AuthenticatedStrategy, '_count_throttled_resources', count)
    started = clock.monotonic()
    cards = asyncio.run(
        PostsStrategy._read_settled_cards(FakePage(), 8, 1, {'A'}, (1.0, 0))  # type: ignore[arg-type]  # a fake page
    )
    return cards, clock.monotonic() - started


def test_a_card_dropped_while_others_arrive_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = ({'key': key} for key in 'ABC')

    cards, _ = _read_settled(monkeypatch, [[a], [a, b], [c]], refused=0)

    assert cards == [a, b, c]


@pytest.mark.parametrize('refused, is_waited_out', [(0, True), (1, False)])
def test_a_refusal_ends_the_wait_for_new_cards(
    monkeypatch: pytest.MonkeyPatch, refused: int, is_waited_out: bool
) -> None:
    cards, seconds = _read_settled(monkeypatch, [[{'key': 'A'}]], refused)

    assert cards == [{'key': 'A'}]
    assert (seconds >= 8) is is_waited_out
