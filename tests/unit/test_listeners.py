"""Which callbacks an event reaches, and which callbacks on() accepts for it."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventPostData, Events
from linkedin_jobs_scraper.exceptions import CallbackException
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper


@pytest.fixture
def scraper(monkeypatch: pytest.MonkeyPatch) -> LinkedinScraper:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    return LinkedinScraper()


def test_a_once_callback_is_not_run_again_after_a_later_callback_raised(
    scraper: LinkedinScraper,
) -> None:
    calls: list[str] = []

    def failing() -> None:
        raise ValueError('bug in the callback')

    scraper.once(Events.END, lambda: calls.append('once'))
    scraper.on(Events.END, failing)

    with pytest.raises(CallbackException):
        asyncio.run(scraper._emit(Events.END))
    with pytest.raises(CallbackException):
        asyncio.run(scraper._emit(Events.END))

    assert calls == ['once']


def test_a_callback_added_by_a_callback_waits_for_the_next_event(
    scraper: LinkedinScraper,
) -> None:
    calls: list[str] = []

    def adding() -> None:
        calls.append('adding')
        scraper.once(Events.END, lambda: calls.append('added'))

    scraper.once(Events.END, adding)

    asyncio.run(scraper._emit(Events.END))
    assert calls == ['adding']

    asyncio.run(scraper._emit(Events.END))
    assert calls == ['adding', 'added']


def test_a_callback_removed_by_a_callback_is_not_run(scraper: LinkedinScraper) -> None:
    calls: list[str] = []

    def removed() -> None:
        calls.append('removed')

    scraper.on(Events.END, lambda: scraper.remove_listener(Events.END, removed))
    scraper.on(Events.END, removed)

    asyncio.run(scraper._emit(Events.END))

    assert calls == []


def test_a_callback_with_a_keyword_only_parameter_is_refused(scraper: LinkedinScraper) -> None:
    def keyword_only(*, data: object) -> None:
        pass

    with pytest.raises(ValueError, match='must accept 1 argument'):
        scraper.on(Events.DATA, keyword_only)


def test_a_callback_with_a_parameter_of_its_own_default_is_accepted(
    scraper: LinkedinScraper,
) -> None:
    received: list[object] = []

    def with_default(data: object, extra: object = None) -> None:
        received.append(data)

    def variadic(*args: object) -> None:
        received.extend(args)

    scraper.on(Events.ERROR, with_default)
    scraper.on(Events.END, variadic)
    asyncio.run(scraper._emit(Events.ERROR, 'failure'))
    asyncio.run(scraper._emit(Events.END))

    assert received == ['failure']


def test_a_callback_taking_too_few_arguments_is_refused(scraper: LinkedinScraper) -> None:
    with pytest.raises(ValueError, match='DATA'):
        scraper.on(Events.DATA, lambda: None)


def test_a_post_reaches_callbacks_of_one_argument(scraper: LinkedinScraper) -> None:
    received: list[object] = []
    scraper.on(Events.POST_DATA, received.append)
    with pytest.raises(ValueError, match='POST_DATA'):
        scraper.on(Events.POST_DATA, lambda: None)

    post = EventPostData(link='https://www.linkedin.com/feed/update/urn:li:activity:1/')
    asyncio.run(scraper._emit(Events.POST_DATA, post))

    assert received == [post]
