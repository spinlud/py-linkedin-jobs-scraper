"""The exit code and the error lines of `lijs job`, `lijs jobs` and `lijs posts`, run through
main() with a fake browser in place of Chrome. No network, no browser."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

import pytest

from linkedin_jobs_scraper import login
from linkedin_jobs_scraper.cli.args import CliConfig
from linkedin_jobs_scraper.cli.events import Feedback
from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventData, EventNotFound, EventPostData, Events
from linkedin_jobs_scraper.filters import PostSortFilters
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import PostQuery
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils.browser import Error

from .test_interrupts import (
    JOB_ID,
    Calls,
    SignedInBrowser,
    UnrenderedJobBrowser,
    install_browsers,
)
from .test_job_events import JOB_IDS, FakePage, fake_browser, install_fake_clock

main_module = importlib.import_module('linkedin_jobs_scraper.cli.main')
scraper_module = importlib.import_module('linkedin_jobs_scraper.linkedin_scraper')

NAVIGATION_FAILURE = 'net::ERR_PROXY_CONNECTION_FAILED at https://www.linkedin.com/'


@pytest.fixture(autouse=True)
def _offline_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(Config, 'LI_RM_COOKIE', None)
    monkeypatch.setattr(Config, 'LI_BCOOKIE', None)
    monkeypatch.delenv('LOG_LEVEL', raising=False)
    install_fake_clock(monkeypatch)
    monkeypatch.setattr(authenticated_strategy, 'SINGLE_JOB_PANEL_TIMEOUT', 0.2)


class NoNetworkBrowser(SignedInBrowser):
    """Every navigation fails, as through a proxy that is down."""

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        raise Error(NAVIGATION_FAILURE + '\nCall log:\n  - navigating to url')


class NotFoundBrowser(SignedInBrowser):
    """The job's page says the job does not exist."""

    job_state = 'not-found'


def _error_lines(text: str) -> list[str]:
    return [line for line in text.split('\n') if line.startswith('❌')]


def _job(*flags: str) -> list[str]:
    return [*flags, 'job', JOB_ID, '--no-color']


def _jobs(*flags: str) -> list[str]:
    return [*flags, 'jobs', 'engineer', '--geo-id', '103350119', '--limit', '1', '--no-color']


def test_job_delivered_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_browsers(monkeypatch, SignedInBrowser, Calls())

    exit_code = main_module.main(_job())
    captured = capsys.readouterr()

    assert exit_code == 0
    assert JOB_ID in captured.out
    assert _error_lines(captured.err) == []


def test_job_with_an_error_event_exits_1_with_one_line_and_one_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_browsers(monkeypatch, NoNetworkBrowser, Calls())

    exit_code = main_module.main(_job())
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ''
    assert _error_lines(captured.err) == [f'❌ error: {NAVIGATION_FAILURE}']
    # The library logger prints the traceback; the CLI line does not repeat it
    assert captured.err.count('Traceback (most recent call last):') == 1
    assert 'could not load job' not in captured.err


@pytest.mark.parametrize(('flags', 'log_level'), [((), None), (('--quiet',), None), ((), 'ERROR')])
def test_job_that_did_not_load_exits_1_with_a_line_even_when_quiet(
    flags: tuple[str, ...],
    log_level: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if log_level is not None:
        monkeypatch.setenv('LOG_LEVEL', log_level)
    install_browsers(monkeypatch, UnrenderedJobBrowser, Calls())
    url = f'https://www.linkedin.com/jobs/view/{JOB_ID}/?trackingId=abc#frag'

    exit_code = main_module.main([*flags, 'job', url, '--no-color'])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ''
    assert _error_lines(captured.err) == [f'❌ error: could not load job {JOB_ID}']


def test_job_not_found_exits_3_without_the_unloaded_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_browsers(monkeypatch, NotFoundBrowser, Calls())

    exit_code = main_module.main(_job())
    captured = capsys.readouterr()

    assert exit_code == 3
    assert _error_lines(captured.err) == []
    assert f'job not found: {JOB_ID}' in captured.err


def test_job_with_an_invalid_session_and_an_error_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_config: CliConfig, _writer: object, feedback: Feedback, _spinner: object) -> None:
        feedback.on_error('boom')
        feedback.on_invalid_session()

    monkeypatch.setattr(main_module, '_dispatch', refuse)

    exit_code = main_module.main(_job())
    captured = capsys.readouterr()

    assert exit_code == 2
    assert _error_lines(captured.err) == [
        '❌ error: boom',
        '❌ error: session invalid or refused',
    ]


def test_jobs_with_a_query_error_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_browsers(monkeypatch, NoNetworkBrowser, Calls())

    exit_code = main_module.main(_jobs('--quiet'))
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ''
    assert _error_lines(captured.err) == [f'❌ error: {NAVIGATION_FAILURE}']
    assert captured.err.count('Traceback (most recent call last):') == 1


def test_jobs_with_a_failed_job_keeps_the_others_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        scraper_module, 'open_browser', fake_browser(FakePage(broken_job_id=JOB_IDS[0]))
    )

    exit_code = main_module.main(_jobs('--quiet'))
    captured = capsys.readouterr()

    assert exit_code == 1
    assert JOB_IDS[1] in captured.out
    assert JOB_IDS[0] not in captured.out
    assert _error_lines(captured.err) == ['❌ error: Execution context was destroyed']
    assert captured.err.count('Traceback (most recent call last):') == 1


def test_jobs_delivered_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(FakePage()))

    exit_code = main_module.main(_jobs('--quiet'))
    captured = capsys.readouterr()

    assert exit_code == 0
    assert JOB_IDS[0] in captured.out
    assert _error_lines(captured.err) == []


def test_programmatic_scrape_job_still_skips_an_unloaded_job_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_browsers(monkeypatch, UnrenderedJobBrowser, Calls())
    delivered: list[EventData] = []
    errors: list[str] = []
    not_found: list[EventNotFound] = []
    invalid_sessions: list[None] = []
    scraper = LinkedinScraper()
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)
    scraper.on(Events.NOT_FOUND, not_found.append)
    scraper.on(Events.INVALID_SESSION, lambda: invalid_sessions.append(None))

    scraper.scrape_job(JOB_ID)

    assert (delivered, errors, not_found, invalid_sessions) == ([], [], [], [])


def test_jobs_with_an_interactive_login_that_could_not_check_the_profile_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    profile = tmp_path / 'profile'
    profile.mkdir()
    (profile / 'Local State').write_text('{}')
    opened: list[object] = []

    async def unchecked(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError(login.CHECK_FAILED_MESSAGE)

    def no_browser(*args: object, **_kwargs: object) -> None:
        opened.append(args)
        raise AssertionError('no browser may open')

    monkeypatch.setattr(scraper_module, 'ensure_session', unchecked)
    monkeypatch.setattr(scraper_module, 'open_browser', no_browser)
    monkeypatch.setattr(login, 'open_browser', no_browser)

    exit_code = main_module.main(
        [*_jobs('--quiet'), '--interactive-login', '--chrome-profile', str(profile)]
    )
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ''
    assert captured.err == f'error: {login.CHECK_FAILED_MESSAGE}\n'
    assert opened == []


class PostsSearch:
    """Stands for the search of posts: records what was asked and emits the given events."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *events: tuple[Events, EventPostData | str]
    ) -> None:
        self.queries: list[PostQuery] = []

        def scrape_posts(scraper: LinkedinScraper, query: PostQuery) -> None:
            self.queries.append(query)
            for event, value in events:
                asyncio.run(scraper._emit(event, value))

        def scrape_job(*_args: object, **_kwargs: object) -> None:
            raise AssertionError('a search of posts is not a job')

        monkeypatch.setattr(LinkedinScraper, 'scrape_posts', scrape_posts)
        monkeypatch.setattr(LinkedinScraper, 'scrape_job', scrape_job)


def _posts(*flags: str) -> list[str]:
    return ['posts', 'engineer', '--sort', 'top', '--no-color', *flags]


def test_posts_are_searched_and_written(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    search = PostsSearch(
        monkeypatch, (Events.POST_DATA, EventPostData(query='engineer', author_name='Ada Example'))
    )

    exit_code = main_module.main(_posts('-f', 'jsonl', '--fields', 'query,author_name'))
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == '{"query": "engineer", "author_name": "Ada Example"}\n'
    assert 'job-posts-only sort=top' in captured.err
    assert [(query.query, query.filters.sort_by) for query in search.queries] == [
        ('engineer', PostSortFilters.TOP)
    ]


def test_posts_that_match_nothing_exit_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    PostsSearch(monkeypatch)

    exit_code = main_module.main(_posts())
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ''
    assert _error_lines(captured.err) == []


def test_posts_with_an_error_event_exit_1_and_keep_the_others(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    PostsSearch(
        monkeypatch,
        (Events.POST_DATA, EventPostData(author_name='Ada Example')),
        (Events.ERROR, 'boom'),
    )

    exit_code = main_module.main(_posts())
    captured = capsys.readouterr()

    assert exit_code == 1
    assert 'Ada Example' in captured.out
    assert _error_lines(captured.err) == ['❌ error: boom']


def test_posts_with_an_unknown_field_exit_2_before_a_search(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    search = PostsSearch(monkeypatch)

    exit_code = main_module.main(_posts('--fields', 'title'))

    assert exit_code == 2
    assert "unknown field 'title'" in capsys.readouterr().err
    assert search.queries == []
