"""How a run gets a LinkedIn session, keeps it, and gives up on it."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventMetrics, Events
from linkedin_jobs_scraper.exceptions import InvalidCookieException
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.login import _is_sign_in_page
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.utils.browser import Error
from linkedin_jobs_scraper.utils.constants import FEED_URL
from linkedin_jobs_scraper.utils.job_record import RawJobRecord
from linkedin_jobs_scraper.utils.session import is_sign_in_path

from .test_job_events import (
    JOB_IDS,
    FakeContext,
    FakePage,
    fake_browser,
    install_fake_clock,
    scraper_module,
)

Cookie = dict[str, object]

# Where Chrome shows a document that failed to load
ERROR_PAGE_URL = 'chrome-error://chromewebdata/'

YEAR = 365 * 24 * 60 * 60


class LinkedinContext(FakeContext):
    """The cookie jar of the browser, and every write to it."""

    def __init__(self, jar: dict[str, str]) -> None:
        super().__init__(session=None)
        self.cookie_jar.update(jar)
        self.added: list[Cookie] = []
        self.deleted: list[str] = []

    async def add_cookies(self, cookies: Sequence[Cookie]) -> None:
        self.added.extend(cookies)
        await super().add_cookies(cookies)

    async def clear_cookies(self, name: str | None = None) -> None:
        self.deleted.append(str(name))
        await super().clear_cookies(name)


class LinkedinBrowser(FakePage):
    """A browser, and the sessions LinkedIn accepts from it or issues to it.

    A page of results renders only with an accepted session. Without one, or with a retired one,
    LinkedIn shows its logged out page. Chrome's error page is sent no cookie.
    """

    def __init__(
        self,
        jar: dict[str, str] | None = None,
        accepted: tuple[str, ...] = (),
        remembered: tuple[str, str] | None = None,
        issued: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self.jar_context = LinkedinContext(jar or {})
        self.jar_context.tabs.append(self)
        self.context = self.jar_context
        self.jar = self.jar_context.cookie_jar
        self.accepted = set(accepted)
        self.remembered = remembered
        self.issued = iter(issued)
        self.opened: list[str] = []
        self.before_search: Callable[[int], None] = lambda _number: None
        self.before_card: Callable[[str], None] = lambda _job_id: None
        self._is_error_page = False

    @property
    def added(self) -> list[Cookie]:
        return self.jar_context.added

    @property
    def deleted(self) -> list[str]:
        return self.jar_context.deleted

    @property
    def is_error_page(self) -> bool:
        return self._is_error_page

    @is_error_page.setter
    def is_error_page(self, value: bool) -> None:
        self._is_error_page = value
        if value:
            self.url = ERROR_PAGE_URL

    @property
    def searches(self) -> int:
        return len([url for url in self.opened if '/jobs/search' in url])

    @property
    def _is_signed_in(self) -> bool:
        return self.jar.get('li_at') in self.accepted

    def navigate(self, url: str) -> None:
        super().navigate(url)
        self.opened.append(url)
        self._is_error_page = False
        if '/jobs/search' in url:
            self.before_search(self.searches)
        pair = tuple(self.jar.get(name, '') for name in ('li_rm', 'bcookie'))
        if url == FEED_URL and pair == self.remembered:
            session = next(self.issued, None)
            if session is not None:
                self.accepted.add(session)
                self.jar['li_at'] = session

    def answer(self, script: str, arg: object) -> object:
        if 'document.location.hostname' in script:
            return 'chromewebdata' if self.is_error_page else 'www.linkedin.com'
        if '!document.querySelector(appShell) &&' in script:
            return not self.is_error_page and not self._is_signed_in
        if 'performance.timeOrigin' in script:
            return None
        if 'document.title' in script:
            return None
        if 'responseStatus' in script:
            return 429 if self.is_error_page else 200
        if self.is_error_page or not self._is_signed_in:
            return None
        return super().answer(script, arg)

    def read_card(self, job_id: str) -> RawJobRecord:
        self.before_card(job_id)
        return super().read_card(job_id)


@dataclass
class Outcome:
    job_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    refreshed: list[str] = field(default_factory=list)
    metrics: list[EventMetrics] = field(default_factory=list)
    invalid_sessions: int = 0
    error: InvalidCookieException | None = None


class Run(Protocol):
    def __call__(
        self,
        browser: LinkedinBrowser,
        *,
        has_profile: bool = False,
        li_at: str | None = None,
        li_rm: str | None = None,
        bcookie: str | None = None,
    ) -> Outcome: ...


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Run:
    """Search for the two jobs of `JOB_IDS` with a browser and the cookies of the environment."""
    profile = tmp_path / 'profile'
    profile.mkdir()
    (profile / 'Local State').write_text('{}')
    install_fake_clock(monkeypatch)

    def run_search(
        browser: LinkedinBrowser,
        *,
        has_profile: bool = False,
        li_at: str | None = None,
        li_rm: str | None = None,
        bcookie: str | None = None,
    ) -> Outcome:
        monkeypatch.setattr(Config, 'LI_AT_COOKIE', li_at)
        monkeypatch.setattr(Config, 'LI_RM_COOKIE', li_rm)
        monkeypatch.setattr(Config, 'LI_BCOOKIE', bcookie)
        monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(browser))

        outcome = Outcome()

        def on_invalid_session() -> None:
            outcome.invalid_sessions += 1

        scraper = LinkedinScraper(chrome_user_data_dir=str(profile) if has_profile else None)
        scraper.on(Events.DATA, lambda data: outcome.job_ids.append(data.job_id))
        scraper.on(Events.ERROR, outcome.errors.append)
        scraper.on(Events.METRICS, outcome.metrics.append)
        scraper.on(Events.INVALID_SESSION, on_invalid_session)
        scraper.on(
            Events.SESSION_REFRESHED, lambda session: outcome.refreshed.append(session.li_at)
        )
        options = QueryOptions(locations=['103350119'], limit=len(JOB_IDS))
        try:
            scraper.run(Query(query='engineer', options=options))
        except InvalidCookieException as e:
            outcome.error = e
        return outcome

    return run_search


def test_the_session_of_a_profile_wins_over_the_supplied_credentials(run: Run) -> None:
    browser = LinkedinBrowser(jar={'li_at': 'profile'}, accepted=('profile', 'supplied'))
    outcome = run(browser, has_profile=True, li_at='supplied', li_rm='rm', bcookie='b')

    assert outcome.job_ids == JOB_IDS
    assert browser.added == []
    assert FEED_URL not in browser.opened


def test_a_supplied_session_cookie_is_injected_for_the_domain_linkedin_uses(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))
    outcome = run(browser, li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert browser.added == [
        {
            'name': 'li_at',
            'value': 'supplied',
            'domain': '.www.linkedin.com',
            'path': '/',
            'expires': -1,
        }
    ]
    assert outcome.refreshed == []


def test_a_remember_me_pair_is_exchanged_for_a_session_that_is_reported(run: Run) -> None:
    browser = LinkedinBrowser(remembered=('rm', 'b'), issued=('issued',))
    outcome = run(browser, li_rm='rm', bcookie='b', li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert outcome.refreshed == ['issued']
    assert [(cookie['name'], cookie['value'], cookie['domain']) for cookie in browser.added] == [
        ('li_rm', 'rm', '.www.linkedin.com'),
        ('bcookie', 'b', '.linkedin.com'),
    ]


def test_an_injected_pair_is_kept_for_a_year(run: Run) -> None:
    browser = LinkedinBrowser(remembered=('rm', 'b'), issued=('issued',))
    run(browser, li_rm='rm', bcookie='b')

    assert [cookie['expires'] for cookie in browser.added] == [
        pytest.approx(time.time() + YEAR, abs=60),
        pytest.approx(time.time() + YEAR, abs=60),
    ]


def test_the_pair_of_a_profile_is_never_overwritten(run: Run) -> None:
    browser = LinkedinBrowser(
        jar={'li_rm': 'own', 'bcookie': 'own-b'}, remembered=('own', 'own-b'), issued=('issued',)
    )
    outcome = run(browser, has_profile=True, li_rm='rm', bcookie='b')

    assert outcome.job_ids == JOB_IDS
    assert browser.added == []


@pytest.mark.parametrize('li_rm, bcookie', [('rm', None), (None, 'b')])
def test_half_a_pair_is_not_injected(run: Run, li_rm: str | None, bcookie: str | None) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))
    outcome = run(browser, li_at='supplied', li_rm=li_rm, bcookie=bcookie)

    assert outcome.job_ids == JOB_IDS
    assert [cookie['name'] for cookie in browser.added] == ['li_at']
    assert FEED_URL not in browser.opened


@pytest.mark.parametrize('has_profile', [True, False])
def test_a_refused_pair_falls_back_to_the_supplied_session(run: Run, has_profile: bool) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))
    outcome = run(browser, has_profile=has_profile, li_rm='rm', bcookie='b', li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert [cookie['name'] for cookie in browser.added] == ['li_rm', 'bcookie', 'li_at']


def test_a_refused_pair_with_nothing_to_fall_back_on_ends_the_run(run: Run) -> None:
    browser = LinkedinBrowser()
    outcome = run(browser, li_rm='rm', bcookie='b')

    assert outcome.error is not None
    assert outcome.invalid_sessions == 1
    assert browser.searches == 0


def test_a_session_linkedin_clears_is_rebuilt_and_the_page_opened_again(run: Run) -> None:
    browser = LinkedinBrowser(
        jar={'li_at': 'retired', 'li_rm': 'rm', 'bcookie': 'b'},
        remembered=('rm', 'b'),
        issued=('issued',),
    )

    def clear_retired_session(_number: int) -> None:
        if browser.jar.get('li_at') == 'retired':
            del browser.jar['li_at']

    browser.before_search = clear_retired_session
    outcome = run(browser, has_profile=True)

    assert outcome.job_ids == JOB_IDS
    assert outcome.refreshed == ['issued']
    assert outcome.invalid_sessions == 0
    assert browser.searches == 2


def test_a_refused_session_left_in_the_jar_is_removed_before_signing_in_again(run: Run) -> None:
    browser = LinkedinBrowser(jar={'li_at': 'retired'}, accepted=('supplied',))
    outcome = run(browser, has_profile=True, li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert browser.deleted == ['li_at']
    assert browser.searches == 2


def test_the_refused_session_is_not_taken_for_the_one_linkedin_issues(run: Run) -> None:
    browser = LinkedinBrowser(
        jar={'li_at': 'retired', 'li_rm': 'rm', 'bcookie': 'b'}, accepted=('supplied',)
    )
    outcome = run(browser, has_profile=True, li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert [cookie['value'] for cookie in browser.added] == ['supplied']


def test_a_session_cleared_again_after_signing_in_again_ends_the_run(run: Run) -> None:
    browser = LinkedinBrowser()

    def clear_session(_number: int) -> None:
        browser.jar.pop('li_at', None)

    browser.before_search = clear_session
    outcome = run(browser, li_at='retired')

    assert outcome.error is not None
    assert outcome.invalid_sessions == 1
    assert browser.searches == 2


def test_a_throttled_page_says_nothing_about_the_session(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))

    def throttle(_number: int) -> None:
        browser.is_error_page = True

    browser.before_search = throttle
    outcome = run(browser, li_at='supplied')

    assert outcome.error is None
    assert outcome.invalid_sessions == 0
    assert browser.deleted == []
    assert [cookie['name'] for cookie in browser.added] == ['li_at']


def test_a_throttled_page_is_opened_again_with_the_same_session(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))

    def throttle_once(number: int) -> None:
        browser.is_error_page = number == 1

    browser.before_search = throttle_once
    outcome = run(browser, li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert [cookie['name'] for cookie in browser.added] == ['li_at']


def test_a_session_lost_part_way_is_rebuilt_without_delivering_a_job_twice(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))
    losses = iter([True])

    def lose_session_once(job_id: str) -> None:
        if job_id == JOB_IDS[1] and next(losses, False):
            del browser.jar['li_at']
            raise Error('the document is being replaced')

    browser.before_card = lose_session_once
    outcome = run(browser, li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert len(outcome.errors) == 1
    assert outcome.invalid_sessions == 0
    # The page without a session, then the same page with the new one
    assert browser.searches == 1 + 2


def test_the_jobs_left_when_a_session_is_lost_are_retried_and_not_failed(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))
    losses = iter([True])

    def lose_session_once(_job_id: str) -> None:
        if next(losses, False):
            del browser.jar['li_at']
            raise Error('the document is being replaced')

    browser.before_card = lose_session_once
    outcome = run(browser, li_at='supplied')

    assert outcome.job_ids == JOB_IDS
    assert [metrics.failed for metrics in outcome.metrics] == [1]


def test_a_session_lost_part_way_every_time_is_rebuilt_twice(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))

    def lose_session(_job_id: str) -> None:
        del browser.jar['li_at']
        raise Error('the document is being replaced')

    browser.before_card = lose_session
    outcome = run(browser, li_at='supplied')

    assert outcome.job_ids == []
    assert outcome.error is None
    assert browser.searches == 1 + 2 + 2


def test_a_failure_on_an_error_page_does_not_spend_a_credential(run: Run) -> None:
    browser = LinkedinBrowser(accepted=('supplied',))

    def fail_on_an_error_page(job_id: str) -> None:
        if job_id == JOB_IDS[0]:
            browser.is_error_page = True
            raise Error('the document is being replaced')

    browser.before_card = fail_on_an_error_page
    outcome = run(browser, li_at='supplied')

    assert len(outcome.errors) == 1
    assert outcome.invalid_sessions == 0
    assert [cookie['name'] for cookie in browser.added] == ['li_at']


def test_a_run_ending_on_an_error_page_still_reports_the_issued_session(run: Run) -> None:
    browser = LinkedinBrowser(remembered=('rm', 'b'), issued=('issued',))

    def fail_on_an_error_page(job_id: str) -> None:
        if job_id == JOB_IDS[1]:
            browser.is_error_page = True
            raise Error('the document is being replaced')

    browser.before_card = fail_on_an_error_page
    browser.before_search = lambda number: setattr(browser, 'is_error_page', number > 1)
    outcome = run(browser, li_rm='rm', bcookie='b')

    assert outcome.refreshed == ['issued']


def test_a_throttled_feed_does_not_end_the_run_as_a_refused_session(run: Run) -> None:
    class ThrottledFeed(LinkedinBrowser):
        def navigate(self, url: str) -> None:
            super().navigate(url)
            self.is_error_page = url == FEED_URL

    browser = ThrottledFeed(remembered=('rm', 'b'), issued=('issued',))
    outcome = run(browser, li_rm='rm', bcookie='b')

    assert outcome.error is None
    assert outcome.invalid_sessions == 0
    assert browser.searches == 0


@pytest.mark.parametrize(
    'url',
    [
        'https://www.linkedin.com/login/',
        'https://www.linkedin.com/login?session_redirect=%2Fjobs%2F',
        'https://www.linkedin.com/uas/login?trk=guest',
        'https://www.linkedin.com/checkpoint/lg/login-submit',
        'https://www.linkedin.com/authwall?trk=bf',
    ],
)
def test_a_sign_in_path_is_recognised(url: str) -> None:
    assert is_sign_in_path(url)


@pytest.mark.parametrize(
    'url',
    [
        'https://www.linkedin.com/',
        'https://www.linkedin.com/jobs/search-results/?keywords=login',
        'https://www.linkedin.com/feed/?session_redirect=%2Flogin',
        'https://www.linkedin.com/feed/?next=/authwall',
        'https://www.linkedin.com/company/login-ltd/',
        'https://example.com/login',
        'https://example.com/authwall',
    ],
)
def test_a_sign_in_path_in_the_query_string_deeper_or_off_linkedin_is_not_one(url: str) -> None:
    assert not is_sign_in_path(url)


@pytest.mark.parametrize(
    'url, is_sign_in',
    [
        ('https://www.linkedin.com/login/', True),
        ('https://www.linkedin.com/feed/?session_redirect=%2Flogin', False),
        ('https://www.linkedin.com/feed/?next=/checkpoint/lg/login', False),
        ('https://example.com/login/', False),
    ],
)
def test_login_judges_the_sign_in_page_by_the_path_of_its_url(url: str, is_sign_in: bool) -> None:
    class NoFormPage(FakePage):
        def answer(self, script: str, arg: object) -> object:
            # A page showing no sign in form
            return False

    page = NoFormPage()
    page.url = url

    assert asyncio.run(_is_sign_in_page(page)) is is_sign_in  # type: ignore[arg-type]  # a fake page
