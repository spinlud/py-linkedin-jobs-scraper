"""Where the apply link of a job is read from: the tab its button opens, or the answer to the
navigation request a server-action button makes. Also what a single job scrape reports."""

from __future__ import annotations

import asyncio
import logging

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import EventData, EventNotFound, Events
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.utils import page_script
from linkedin_jobs_scraper.utils.browser import Error, Page
from linkedin_jobs_scraper.utils.job_record import parse_navigation_apply_link
from linkedin_jobs_scraper.utils.page_script import SCRIPT_TIMEOUT

from .test_interrupts import (
    APPLY_URL,
    JOB_ID,
    NAVIGATION_URL,
    Calls,
    CountedResponse,
    ServerActionBrowser,
    SignedInBrowser,
    install_browsers,
    navigation_body,
)
from .test_job_events import FakeResponse, install_fake_clock

OTHER_URL = 'https://example.com/elsewhere'


@pytest.fixture(autouse=True)
def signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_clock(monkeypatch)
    # A session cookie, so no run looks for a profile on this machine
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')


def _apply_links(monkeypatch: pytest.MonkeyPatch, browser_type: type[SignedInBrowser]) -> list[str]:
    """The apply link a single job scrape and a search deliver, in that order."""
    install_browsers(monkeypatch, browser_type, Calls())
    delivered: list[EventData] = []
    errors: list[str] = []
    scraper = LinkedinScraper()
    scraper.on(Events.DATA, delivered.append)
    scraper.on(Events.ERROR, errors.append)

    scraper.scrape_job(JOB_ID, apply_link=True)
    options = QueryOptions(locations=['103350119'], limit=1, apply_link=True)
    scraper.run(Query(query='engineer', options=options))

    assert errors == []
    return [data.apply_link for data in delivered]


class OtherTabBrowser(SignedInBrowser):
    """A tab on another site is open beside the job, and the apply button opens one more."""

    def __init__(self, calls: Calls | None = None) -> None:
        super().__init__(calls)
        self.other_tab = self.open_tab(OTHER_URL)

    has_apply_button = True

    def click_apply(self) -> None:
        self.open_popup_on(APPLY_URL)


def test_the_apply_link_is_read_from_the_tab_the_button_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _apply_links(monkeypatch, OtherTabBrowser) == [APPLY_URL, APPLY_URL]


def test_a_tab_the_button_did_not_open_is_neither_read_nor_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NothingOpensBrowser(OtherTabBrowser):
        def click_apply(self) -> None:
            pass

    install_browsers(monkeypatch, NothingOpensBrowser, Calls())
    page = NothingOpensBrowser()
    strategy = authenticated_strategy.AuthenticatedStrategy

    found = asyncio.run(strategy._extract_apply_link('[tag]', page))  # type: ignore[arg-type]  # a fake page

    assert found == {'success': False, 'error': 'No tab'}
    assert not page.other_tab.closed


class RedirectedPopup(SignedInBrowser):
    """A tab that shows the page it was opened from before it goes to the apply site."""

    def __init__(self, calls: Calls, source_url: str, readings_before_redirect: int) -> None:
        super().__init__(calls)
        self.source_url = source_url
        self.readings_left = readings_before_redirect

    @property
    def url(self) -> str:
        if self.readings_left > 0:
            self.readings_left -= 1
            return self.source_url
        return APPLY_URL

    @url.setter
    def url(self, _url: str) -> None:
        pass


def test_a_tab_still_on_the_page_it_was_opened_from_is_waited_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RedirectingBrowser(SignedInBrowser):
        has_apply_button = True

        def click_apply(self) -> None:
            popup = RedirectedPopup(self.calls, self.url, readings_before_redirect=3)
            popup.context = self.context
            self.open_popup(popup)

    assert _apply_links(monkeypatch, RedirectingBrowser) == [APPLY_URL, APPLY_URL]


def test_a_tab_that_opens_after_a_slow_first_response_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SlowSiteBrowser(SignedInBrowser):
        async def open_later(self) -> None:
            # A tab opened on a url is reported once that url starts to answer
            await asyncio.sleep(2)
            self.open_popup_on(APPLY_URL)

        has_apply_button = True

        def click_apply(self) -> None:
            self.opening = asyncio.get_running_loop().create_task(self.open_later())

    assert _apply_links(monkeypatch, SlowSiteBrowser) == [APPLY_URL, APPLY_URL]


def test_a_job_found_missing_is_reported_even_when_a_later_reading_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MissingJobBrowser(SignedInBrowser):
        job_state = 'not-found'
        readings = 0

        def answer(self, script: str, arg: object) -> object:
            if script == authenticated_strategy.SINGLE_JOB_STATE_SCRIPT:
                self.readings += 1
                if self.readings > 1:
                    raise Error('Execution context was destroyed')
            return super().answer(script, arg)

    install_browsers(monkeypatch, MissingJobBrowser, Calls())
    not_found: list[EventNotFound] = []
    scraper = LinkedinScraper()
    scraper.on(Events.NOT_FOUND, not_found.append)

    scraper.scrape_job(JOB_ID)

    assert not_found == [EventNotFound(job_id=JOB_ID)]


# The answer to the server-action apply button of job 4479328784, captured live and trimmed to
# the chunks that carry urls, with its tokens, the member and the apply site replaced
CAPTURED_NAVIGATION = (
    '1:"0123456789abcdef0123456789abcdef"\n'
    '2:"SduiTrackingProvenanceProvider"\n'
    '3:I["$1",[],"$2"]\n'
    '1b:"$Sreact.fragment"\n'
    '0:["$","$L3",null,{"version":"0.2.7498","children":["$","div",null,{"data-sdui-screen":'
    '"com.linkedin.sdui.flagshipnav.jobs.ShareYourProfileModal","children":[["$","$L6",null,'
    '{"isOops":false,"screenId":"com.linkedin.sdui.flagshipnav.jobs.ShareYourProfileModal",'
    '"treeId":"TREE-ID-REDACTED=="}]]}]}]\n'
    '1a:["$","div",null,{"children":[["$","$L23","text-attr-0",{"action":{"actions":[{"$type":'
    '"proto.sdui.actions.core.Navigate","value":{"content":{"$case":"url","url":{"$type":'
    '"proto.sdui.actions.core.NavigateToUrl","openInNewTab":false,"interop":false,'
    '"clearBackStack":false,"urlValue":{"$case":"url",'
    '"url":"https://www.linkedin.com/in/member-slug/"}}}}}]},"children":["Member Name"]}],'
    '["$","$L26",null,{"buttonProps":{"text":["Continue"]},"triggers":[{"$type":'
    '"proto.sdui.triggers.Trigger","type":{"$case":"click","click":{"$type":'
    '"proto.sdui.triggers.ClickTrigger"}},"action":{"actions":[{"$type":'
    '"proto.sdui.actions.core.Navigate","value":{"content":{"$case":"back","back":{"$type":'
    '"proto.sdui.actions.core.NavigateBack","alsoRemoveScreen":false,"fallbackUrlOnWeb":""}}}},'
    '{"$type":"proto.sdui.actions.core.Navigate","value":{"content":{"$case":"url","url":'
    '{"$type":"proto.sdui.actions.core.NavigateToUrl","openInNewTab":true,"interop":false,'
    '"clearBackStack":false,"urlValue":{"$case":"url","url":"https://www.linkedin.com/safety/go/'
    '?url=https%3A%2F%2Fjobs%2Eexample%2Ecom%2Facme%2F00000000-0000-0000-0000-000000000000'
    '&urlhash=AbCd&mt=MT-REDACTED&isSdui=true"},"openBehaviorConfig":{"$case":'
    '"openInNewTabOrWindow","openInNewTabOrWindow":{"$type":"google.protobuf.Empty"}}}}}},'
    '{"$type":"proto.sdui.actions.core.ServerRequest","value":{"requestId":'
    '"com.linkedin.sdui.infra.register.cooloff.activity","requestedArguments":{"payload":'
    '{"coolOffToken":"COOL-OFF-TOKEN-REDACTED","actionType":"impression"}}}}]}}]}]]}]\n'
    '13:null\n'
)
CAPTURED_APPLY_SITE = 'https://jobs.example.com/acme/00000000-0000-0000-0000-000000000000'


def test_the_apply_site_is_read_from_a_captured_navigation_answer() -> None:
    assert parse_navigation_apply_link(CAPTURED_NAVIGATION) == CAPTURED_APPLY_SITE


@pytest.mark.parametrize(
    'body',
    [
        '',
        '3:I["$1",[],"$2"]\n1:"a string"\n13:null',
        'not a flight line',
        '0:{"openInNewTab":true,"urlValue":{"$case":"url","url":"https://www.linkedin.com/in/x/"',
        # A LinkedIn page opened in a new tab is no apply site
        '0:{"openInNewTab":true,"urlValue":{"url":"https://www.linkedin.com/psettings/privacy"}}',
        # A redirect that does not open a new tab is the member's own navigation
        '0:' + navigation_body(APPLY_URL, open_in_new_tab=False).split('\n0:', 1)[1],
        '0:{"openInNewTab":true}',
        '0:{"openInNewTab":true,"urlValue":"https://www.linkedin.com/safety/go/?url=x"}',
        '0:{"openInNewTab":"true","urlValue":{"url":"https://www.linkedin.com/safety/go/?url=x"}}',
    ],
)
def test_a_navigation_answer_without_a_new_tab_redirect_has_no_apply_site(body: str) -> None:
    assert parse_navigation_apply_link(body) == ''


def test_the_first_new_tab_redirect_is_the_apply_site_whatever_the_key_order() -> None:
    body = (
        '0:{"urlValue":{"url":"https://www.linkedin.com/psettings/"},"openInNewTab":true}\n'
        '1:[{"urlValue":{"url":"https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fa.example"},'
        '"openInNewTab":true},'
        '{"openInNewTab":true,"urlValue":{"url":"https://www.linkedin.com/safety/go/?url=b"}}]'
    )

    assert parse_navigation_apply_link(body) == 'https://a.example'


class PressRecordingBrowser(ServerActionBrowser):
    def __init__(self, calls: Calls | None = None) -> None:
        super().__init__(calls)
        self.pressed: list[str] = []

    def press(self, key: str) -> None:
        self.pressed.append(key)
        super().press(key)


def _extract(page: SignedInBrowser) -> object:
    strategy = authenticated_strategy.AuthenticatedStrategy
    return asyncio.run(strategy._extract_apply_link('[tag]', page))  # type: ignore[arg-type]  # a fake page


def test_a_server_action_button_delivers_the_apply_site_and_its_modal_is_dismissed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _apply_links(monkeypatch, ServerActionBrowser) == [APPLY_URL, APPLY_URL]

    page = ServerActionBrowser()
    assert _extract(page) == {'success': True, 'apply_link': APPLY_URL}
    assert not page.dialog_open
    assert page.listeners == {'popup': [], 'response': []}


def test_an_answer_to_another_request_is_not_read() -> None:
    class OtherAnswersBrowser(SignedInBrowser):
        has_apply_button = True

        def click_apply(self) -> None:
            body = navigation_body(APPLY_URL)
            self.respond(FakeResponse(NAVIGATION_URL, body, status=500))
            self.respond(
                FakeResponse(
                    'https://www.linkedin.com/flagship-web/rsc-action/actions/server-request',
                    body,
                )
            )

    assert _extract(OtherAnswersBrowser()) == {'success': False, 'error': 'No tab'}


def test_the_navigation_answer_wins_over_a_tab_and_the_tab_is_closed() -> None:
    class BothBrowser(ServerActionBrowser):
        def click_apply(self) -> None:
            self.tab = self.open_popup_on('about:blank')
            super().click_apply()

    page = BothBrowser()

    assert _extract(page) == {'success': True, 'apply_link': APPLY_URL}
    assert page.tab.closed


def test_a_navigation_answer_without_an_apply_site_leaves_the_tab_to_be_read() -> None:
    class EmptyAnswerBrowser(PressRecordingBrowser):
        async def open_later(self) -> None:
            await asyncio.sleep(1)
            self.tab = self.open_popup_on(APPLY_URL)

        def click_apply(self) -> None:
            self.respond(CountedResponse(self.calls, NAVIGATION_URL, '3:I["$1",[],"$2"]'))
            self.dialog_open = True
            self.opening = asyncio.get_running_loop().create_task(self.open_later())

    page = EmptyAnswerBrowser()

    assert _extract(page) == {'success': True, 'apply_link': APPLY_URL}
    assert page.tab.closed
    assert page.pressed == ['Escape']
    assert not page.dialog_open


def test_an_unreadable_navigation_answer_waits_for_the_next_one() -> None:
    class UnreadableResponse(FakeResponse):
        async def text(self) -> str:
            raise Error('Response body is unavailable for redirect responses')

    class SecondAnswerBrowser(SignedInBrowser):
        has_apply_button = True

        async def answer_later(self) -> None:
            await asyncio.sleep(1)
            self.respond(FakeResponse(NAVIGATION_URL, navigation_body(APPLY_URL)))

        def click_apply(self) -> None:
            self.respond(UnreadableResponse(NAVIGATION_URL, ''))
            self.answering = asyncio.get_running_loop().create_task(self.answer_later())

    assert _extract(SecondAnswerBrowser()) == {'success': True, 'apply_link': APPLY_URL}


def test_a_tab_on_a_safety_redirect_gives_the_site_it_redirects_to() -> None:
    class RedirectTabBrowser(SignedInBrowser):
        has_apply_button = True

        def click_apply(self) -> None:
            self.open_popup_on(
                'https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample%2Ecom%2Fapply'
            )

    assert _extract(RedirectTabBrowser()) == {'success': True, 'apply_link': APPLY_URL}


def test_a_modal_that_mounts_after_the_answer_is_dismissed() -> None:
    class LateModalBrowser(PressRecordingBrowser):
        async def mount_later(self) -> None:
            await asyncio.sleep(0.5)
            self.dialog_open = True

        def click_apply(self) -> None:
            super().click_apply()
            self.dialog_open = False
            self.mounting = asyncio.get_running_loop().create_task(self.mount_later())

    page = LateModalBrowser()

    assert _extract(page) == {'success': True, 'apply_link': APPLY_URL}
    assert not page.dialog_open
    assert page.pressed == ['Escape']


@pytest.mark.parametrize('failing', ['press', 'stays open'])
def test_a_modal_that_cannot_be_dismissed_costs_nothing(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    class StuckModalBrowser(ServerActionBrowser):
        def press(self, key: str) -> None:
            if failing == 'press':
                raise Error('Target page, context or browser has been closed')

    assert _apply_links(monkeypatch, StuckModalBrowser) == [APPLY_URL, APPLY_URL]


def test_a_job_without_an_apply_button_is_not_clicked_or_waited_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = SignedInBrowser()
    clock = install_fake_clock(monkeypatch)

    assert _extract(page) == {'success': False, 'error': 'No apply button'}
    assert clock.now == 0


def test_an_external_job_without_an_apply_button_has_no_link_and_logs_only_at_debug(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger=Config.LOGGER_NAMESPACE):
        assert _apply_links(monkeypatch, SignedInBrowser) == ['', '']

    # The fake page warns about pacing; only the apply link is judged here
    assert not [
        r for r in caplog.records if r.levelno >= logging.WARNING and 'apply' in r.message.lower()
    ]
    assert [
        r for r in caplog.records if r.levelno == logging.DEBUG and 'No apply button' in r.message
    ]


def test_a_navigation_answer_without_an_apply_site_is_reported_as_such() -> None:
    class NoSiteBrowser(PressRecordingBrowser):
        def click_apply(self) -> None:
            self.respond(FakeResponse(NAVIGATION_URL, '0:{"openInNewTab":false}'))
            self.dialog_open = True

    page = NoSiteBrowser()

    assert _extract(page) == {
        'success': False,
        'error': 'No apply link in navigation response',
    }
    assert page.pressed == ['Escape']


def test_a_tab_that_stays_blank_is_a_timeout_and_no_modal_is_looked_for() -> None:
    class BlankTabBrowser(PressRecordingBrowser):
        def click_apply(self) -> None:
            self.tab = self.open_popup_on('about:blank')
            self.dialog_open = True

    page = BlankTabBrowser()

    assert _extract(page) == {'success': False, 'error': 'Timeout'}
    assert page.pressed == []
    assert page.tab.closed


def test_a_tab_opened_by_a_click_that_then_fails_is_closed() -> None:
    class FailingClickBrowser(SignedInBrowser):
        has_apply_button = True

        def click_apply(self) -> None:
            self.tab = self.open_popup_on('about:blank')
            raise Error('Element is not attached to the DOM')

    page = FailingClickBrowser()

    assert _extract(page) == {'success': False, 'error': 'Element is not attached to the DOM'}
    assert page.tab.closed


def test_an_answer_that_arrives_while_the_click_takes_up_the_deadline_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch)

    class SlowClickBrowser(ServerActionBrowser):
        def click_apply(self) -> None:
            clock.now += 10
            super().click_apply()

    assert _extract(SlowClickBrowser()) == {'success': True, 'apply_link': APPLY_URL}


def test_the_modal_is_looked_for_within_its_own_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    timeouts: list[float] = []
    run_script = page_script.run_script

    async def recording_run_script(
        page: Page, script: str, arg: object = None, timeout: float = SCRIPT_TIMEOUT
    ) -> object:
        if script == authenticated_strategy.DIALOG_OPEN_SCRIPT:
            timeouts.append(timeout)
        return await run_script(page, script, arg, timeout)

    monkeypatch.setattr(authenticated_strategy, 'run_script', recording_run_script)

    assert _extract(ServerActionBrowser()) == {'success': True, 'apply_link': APPLY_URL}
    assert timeouts
    assert max(timeouts) <= authenticated_strategy.DIALOG_TIMEOUT
