"""How a refused or failing session is rebuilt, skipped or reported."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventMetrics, Events
from linkedin_jobs_scraper.exceptions import InvalidCookieException
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy, authenticated_strategy
from linkedin_jobs_scraper.strategies.authenticated_strategy import CardNotRendered
from linkedin_jobs_scraper.utils.browser import Error
from tests.unit.test_job_events import FakePage, _scraper


async def answer_true(*_args: object) -> bool:
    return True


async def answer_false(*_args: object) -> bool:
    return False


async def answer_nothing(*_args: object) -> None:
    return None


async def describe(*_args: object) -> str:
    return ''


def _strategy(monkeypatch: pytest.MonkeyPatch, emitted: list[Events]) -> AuthenticatedStrategy:
    scraper = _scraper(monkeypatch, FakePage())

    async def emit(event: Events, *_args: object) -> None:
        emitted.append(event)

    monkeypatch.setattr(AuthenticatedStrategy, '_describe_page', describe)
    return AuthenticatedStrategy(scraper, emit)


def test_a_refused_session_no_credential_can_replace_aborts_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[Events] = []
    strategy = _strategy(monkeypatch, emitted)

    # LinkedIn cleared the session, and the browser is back on its home page with nothing
    # left to authenticate with
    monkeypatch.setattr(AuthenticatedStrategy, '_open_and_wait', answer_false)
    monkeypatch.setattr(AuthenticatedStrategy, '_is_authenticated_session', answer_false)
    monkeypatch.setattr(AuthenticatedStrategy, '_authenticate', answer_false)
    monkeypatch.setattr(authenticated_strategy, 'is_on_linkedin', answer_true)
    monkeypatch.setattr(authenticated_strategy, 'wait_for_linkedin', answer_true)
    monkeypatch.setattr(authenticated_strategy, 'navigate', answer_nothing)
    monkeypatch.setattr(authenticated_strategy, 'delete_session_cookie', answer_nothing)

    with pytest.raises(InvalidCookieException):
        asyncio.run(strategy._open_results(FakePage(), '[tag]', 'url', True))  # type: ignore[arg-type]  # a fake page

    assert emitted == [Events.INVALID_SESSION]


def test_a_feed_that_fails_to_open_while_recovering_skips_rather_than_aborts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[Events] = []
    strategy = _strategy(monkeypatch, emitted)
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', None)

    async def remember_me(_page: object, name: str) -> str | None:
        return 'remember-me' if name == 'li_rm' else None

    async def failing_navigation(*_args: object) -> None:
        raise Error('net::ERR_TIMED_OUT')

    # The home page stays on screen when the feed never opens
    monkeypatch.setattr(authenticated_strategy, 'get_cookie', remember_me)
    monkeypatch.setattr(authenticated_strategy, 'navigate', failing_navigation)
    monkeypatch.setattr(authenticated_strategy, 'is_on_linkedin', answer_true)

    started = asyncio.run(strategy._require_session(FakePage(), '[tag]', True))  # type: ignore[arg-type]  # a fake page

    assert started is False
    assert emitted == []


@pytest.mark.parametrize('stage', ['card', 'details'])
def test_a_job_that_times_out_on_a_lost_session_says_so(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    strategy = _strategy(monkeypatch, [])

    async def load_card(*_args: object) -> CardNotRendered | dict[str, bool]:
        if stage == 'card':
            return CardNotRendered(success=False, missing=False, error='Timeout')
        return {'success': True}

    async def read_card(*_args: object) -> object:
        return {'id': '1'}

    monkeypatch.setattr(AuthenticatedStrategy, '_load_job_card', load_card)
    monkeypatch.setattr(AuthenticatedStrategy, '_read_job_details', answer_nothing)
    monkeypatch.setattr(AuthenticatedStrategy, '_is_session_lost', answer_true)
    monkeypatch.setattr(authenticated_strategy, 'run_script', read_card)
    monkeypatch.setattr(authenticated_strategy, 'read_job_record', lambda _raw: None)
    monkeypatch.setattr(authenticated_strategy, 'parse_job_record', lambda _raw: Promoted())

    query = Query(query='engineer', options=QueryOptions(locations=['1'], limit=1))
    metrics = EventMetrics()

    outcome = asyncio.run(
        strategy._scrape_listed_job(
            FakePage(),  # type: ignore[arg-type]  # a fake page
            '[tag]',
            query,
            'location',
            '',
            '1',
            0,
            metrics,
            set(),
        )
    )

    assert outcome == 'session-lost'
    assert metrics.failed == 1


class Promoted:
    """A job record that is not promoted, which is all the flow asks of it here."""

    promoted = False
