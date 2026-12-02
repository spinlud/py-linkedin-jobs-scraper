"""The launch with chrome_path, chrome_args and a proxy set: masking holds, and the proxy works or
fails loudly."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import Events
from linkedin_jobs_scraper.exceptions import ProxyAuthenticationError
from linkedin_jobs_scraper.utils.browser import DISABLE_FEATURES, BrowserOptions, open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.page_script import run_script
from linkedin_jobs_scraper.utils.session import wait_for_linkedin

from .conftest import Launch
from .events import record_events
from .fake_linkedin import FakeLinkedin
from .fake_proxy import FakeProxy
from .network_block import THIRD_PARTY_HOST

USER = 'scraper'
PASSWORD = 'secret-pass'

INSTALLED_CHROME = {
    'darwin': Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),
    'linux': Path('/opt/google/chrome/chrome'),
}.get(sys.platform)


@pytest.fixture
def proxy(linkedin: FakeLinkedin) -> Iterator[FakeProxy]:
    with FakeProxy(linkedin.port, USER, PASSWORD).serving() as fake:
        yield fake


async def _read(options: BrowserOptions, script: str) -> object:
    async with open_browser(options=options) as page:
        await page.goto(HOME_URL, wait_until='commit')
        assert await wait_for_linkedin(page)
        return await run_script(page, script)


SIGNALS = """() => ({
    webdriver: navigator.webdriver,
    userAgent: navigator.userAgent,
    width: window.outerWidth,
    screen: screen.width,
})"""


def _assert_masked(signals: object, linkedin: FakeLinkedin) -> None:
    assert isinstance(signals, dict)
    assert signals['webdriver'] is False
    assert 'Headless' not in signals['userAgent']
    assert linkedin.requests
    assert all('Headless' not in r.headers['User-Agent'] for r in linkedin.requests)
    assert all(r.headers['User-Agent'] == signals['userAgent'] for r in linkedin.requests)


def test_chrome_args_change_the_window_and_leave_the_masking(linkedin: FakeLinkedin) -> None:
    options = BrowserOptions.create(chrome_args=['--window-size=1000,700'])

    signals = asyncio.run(_read(options, SIGNALS))

    _assert_masked(signals, linkedin)
    assert isinstance(signals, dict)
    assert signals['width'] == 1000
    # The headless screen is the one the package reports, not Chrome's 800x600
    assert signals['screen'] == 1920


@pytest.mark.skipif(
    INSTALLED_CHROME is None or not INSTALLED_CHROME.exists(), reason='no Chrome at a known path'
)
def test_chrome_path_drives_that_chrome_masked(
    linkedin: FakeLinkedin, launches: list[Launch]
) -> None:
    options = BrowserOptions.create(chrome_path=str(INSTALLED_CHROME))

    signals = asyncio.run(_read(options, SIGNALS))

    _assert_masked(signals, linkedin)
    # The User-Agent is read from that Chrome too
    assert [launch.executable_path for launch in launches] == [str(INSTALLED_CHROME)] * 2


def test_a_proxy_with_its_password_carries_the_run_masked(
    linkedin: FakeLinkedin, proxy: FakeProxy, launches: list[Launch]
) -> None:
    options = BrowserOptions.create(proxy=proxy.url(USER, PASSWORD))

    signals = asyncio.run(_read(options, SIGNALS))

    _assert_masked(signals, linkedin)
    assert 'www.linkedin.com:443' in proxy.tunnels
    assert launches[-1].proxy == {
        'server': f'http://proxy.test:{proxy.port}',
        'username': USER,
        'password': PASSWORD,
    }


def test_a_scrape_through_a_proxy_delivers_the_job(
    linkedin: FakeLinkedin, proxy: FakeProxy
) -> None:
    scraper = LinkedinScraper(slow_mo=0.2, proxy=proxy.url(USER, PASSWORD))
    events = record_events(scraper)

    scraper.scrape_job('4438239210')

    assert [event for event, _ in events] == [Events.DATA]
    assert 'www.linkedin.com:443' in proxy.tunnels


def test_a_proxy_refusing_the_password_raises_and_never_shows_it(
    linkedin: FakeLinkedin, proxy: FakeProxy, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    scraper = LinkedinScraper(slow_mo=0.2, proxy=proxy.url(USER, 'wrong-' + PASSWORD))
    events = record_events(scraper)

    with pytest.raises(ProxyAuthenticationError) as raised:
        scraper.scrape_job('4438239210')

    assert events == []
    assert proxy.refused
    assert linkedin.requests == []
    assert PASSWORD not in str(raised.value)
    assert PASSWORD not in caplog.text


def test_a_chrome_that_does_not_start_never_shows_the_proxy_password(
    proxy: FakeProxy, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    broken_chrome = tmp_path / 'chrome'
    broken_chrome.write_text('#!/bin/sh\necho "cannot start" >&2\nexit 1\n')
    broken_chrome.chmod(0o755)
    scraper = LinkedinScraper(
        slow_mo=0.2, chrome_path=str(broken_chrome), proxy=proxy.url(USER, PASSWORD)
    )
    events = record_events(scraper)

    scraper.scrape_job('4438239210')

    errors = [str(data) for event, data in events if event is Events.ERROR]
    assert errors
    assert all(PASSWORD not in message for message in errors)
    assert PASSWORD not in caplog.text


FRAME_LINKEDIN = """() => new Promise((resolve) => {
    const frame = document.createElement('iframe');
    frame.src = 'https://www.linkedin.com/';
    frame.onload = resolve;
    document.body.appendChild(frame);
})"""


def test_storage_partitioning_is_on(linkedin: FakeLinkedin) -> None:
    async def read_framed() -> object:
        async with open_browser() as page:
            await page.goto(HOME_URL, wait_until='load')
            await run_script(page, "() => localStorage.setItem('first-party', 'seen')")
            await page.goto(f'https://{THIRD_PARTY_HOST}/', wait_until='load')
            await page.evaluate(FRAME_LINKEDIN)
            (framed,) = [frame for frame in page.frames if frame != page.main_frame]
            return await framed.evaluate("() => localStorage.getItem('first-party')")

    # LinkedIn framed by another site has storage of its own, as in a person's Chrome
    assert asyncio.run(read_framed()) is None


def test_patchright_feature_list_is_the_one_replaced(linkedin: FakeLinkedin) -> None:
    async def read_command_line() -> object:
        async with open_browser() as page:
            await page.goto('chrome://version', wait_until='load')
            return await run_script(page, "() => document.querySelector('#command_line').innerText")

    command_line = asyncio.run(read_command_line())

    # Patchright's own list is removed only while it matches the copy the package keeps
    assert isinstance(command_line, str)
    assert [arg for arg in command_line.split() if arg.startswith('--disable-features=')] == [
        DISABLE_FEATURES
    ]


@pytest.mark.skipif(bool(os.environ.get('CI')), reason='a CI runner has no GPU')
def test_webgl_is_there_on_a_machine_with_a_gpu(linkedin: FakeLinkedin) -> None:
    renderer = asyncio.run(
        _read(
            BrowserOptions(),
            """() => {
                const gl = document.createElement('canvas').getContext('webgl');
                return gl ? gl.getParameter(gl.VERSION) : null;
            }""",
        )
    )

    assert renderer is not None


def test_the_sandbox_can_be_turned_off_with_chrome_args(
    linkedin: FakeLinkedin, launches: list[Launch]
) -> None:
    options = BrowserOptions.create(chrome_args=['--no-sandbox'])

    signals = asyncio.run(_read(options, SIGNALS))

    _assert_masked(signals, linkedin)
    assert launches[-1].requested_arguments[-1] == '--no-sandbox'
