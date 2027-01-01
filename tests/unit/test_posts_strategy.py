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
from tests.unit.test_job_events import FakePage, _scraper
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
        strategy._deliver(FakePage(), '[tag]', PostQuery('engineer'), cards, metrics)  # type: ignore[arg-type]  # a fake page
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
