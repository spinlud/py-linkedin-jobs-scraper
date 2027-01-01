"""Every Chrome a test here starts reaches the fake LinkedIn, and no other host."""

from __future__ import annotations

import asyncio
import subprocess
import time
from collections.abc import Iterator, Sequence
from datetime import datetime, tzinfo
from pathlib import Path
from typing import NamedTuple

import pytest
from patchright.async_api import Browser, BrowserContext, BrowserType, ProxySettings

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.strategies import authenticated_strategy, posts_strategy
from linkedin_jobs_scraper.utils import browser as browser_module
from linkedin_jobs_scraper.utils import session_source

from .fake_linkedin import SESSION, FakeLinkedin
from .network_block import assert_blocked, block_arguments

# Several times what the slowest test takes
TEST_TIMEOUT = 30


class Launch(NamedTuple):
    """A browser the package started, the arguments it asked for, the block not included, and
    the binary and proxy it asked for."""

    browser: Browser | BrowserContext
    requested_arguments: list[str]
    executable_path: str | Path | None = None
    proxy: ProxySettings | None = None


def block_browsers(
    monkeypatch: pytest.MonkeyPatch,
    port: int,
    closes_at: float | None = None,
    closed_on_time: list[Browser | BrowserContext] | None = None,
) -> list[Launch]:
    """
    Cut off every browser the package starts, the short one that reads the User-Agent included

    The block is added to the arguments the package passes, on their way to Chrome. A browser
    still open at closes_at, a time.monotonic() value, is closed on the loop that runs it: a
    search that no longer finds its jobs goes on from page to page, and without a browser it
    ends. Each browser closed that way is added to closed_on_time.
    """
    launches: list[Launch] = []
    launch = BrowserType.launch
    launch_persistent_context = BrowserType.launch_persistent_context
    closing: list[asyncio.Task[None]] = []

    def close_on_time(browser: Browser | BrowserContext) -> None:
        if closes_at is None:
            return
        loop = asyncio.get_running_loop()

        def close() -> None:
            if closed_on_time is not None:
                closed_on_time.append(browser)
            closing.append(loop.create_task(browser.close()))

        loop.call_later(closes_at - time.monotonic(), close)

    def recorded(launched: Launch) -> None:
        launches.append(launched)
        close_on_time(launched.browser)

    async def blocked_launch(
        self: BrowserType,
        *,
        channel: str | None = None,
        executable_path: str | Path | None = None,
        headless: bool | None = None,
        args: Sequence[str] | None = None,
    ) -> Browser:
        browser = await launch(
            self,
            channel=channel,
            executable_path=executable_path,
            headless=headless,
            args=[*(args or []), *block_arguments(port)],
        )
        recorded(Launch(browser, list(args or []), executable_path))
        return browser

    async def blocked_launch_persistent_context(
        self: BrowserType,
        user_data_dir: str | Path,
        *,
        channel: str | None = None,
        executable_path: str | Path | None = None,
        headless: bool | None = None,
        no_viewport: bool | None = None,
        accept_downloads: bool | None = None,
        chromium_sandbox: bool | None = None,
        ignore_default_args: bool | Sequence[str] | None = None,
        args: Sequence[str] | None = None,
        proxy: ProxySettings | None = None,
    ) -> BrowserContext:
        context = await launch_persistent_context(
            self,
            user_data_dir,
            channel=channel,
            executable_path=executable_path,
            headless=headless,
            no_viewport=no_viewport,
            accept_downloads=accept_downloads,
            chromium_sandbox=chromium_sandbox,
            ignore_default_args=ignore_default_args,
            args=[*(args or []), *block_arguments(port, proxy)],
            proxy=proxy,
        )
        recorded(Launch(context, list(args or []), executable_path, proxy))
        return context

    monkeypatch.setattr(BrowserType, 'launch', blocked_launch)
    monkeypatch.setattr(BrowserType, 'launch_persistent_context', blocked_launch_persistent_context)
    return launches


@pytest.fixture(scope='session')
def certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp('tls')
    path = directory / 'certificate.pem'
    key = directory / 'key.pem'
    command = 'openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=www.linkedin.com'
    subprocess.run(
        [*command.split(), '-keyout', str(key), '-out', str(path)], check=True, capture_output=True
    )
    path.write_text(path.read_text() + key.read_text())
    return path


@pytest.fixture(scope='session', autouse=True)
def _block_holds(certificate: Path) -> None:
    """No test runs unless another host is seen to be unreachable."""
    with FakeLinkedin(certificate).serving() as fake, pytest.MonkeyPatch.context() as patch:
        block_browsers(patch, fake.port)
        try:
            assert_blocked(fake)
        except AssertionError as e:
            pytest.exit(f'The network block does not hold: {e}', returncode=1)


@pytest.fixture
def linkedin(certificate: Path) -> Iterator[FakeLinkedin]:
    with FakeLinkedin(certificate).serving() as fake:
        yield fake


@pytest.fixture(autouse=True)
def launches(
    monkeypatch: pytest.MonkeyPatch, linkedin: FakeLinkedin, tmp_path: Path
) -> Iterator[list[Launch]]:
    monkeypatch.setattr(browser_module, '_masked_user_agents', {})
    # With a cookie Chrome gets a profile of its own, deleted when it closes
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', SESSION)
    monkeypatch.setattr(Config, 'LI_RM_COOKIE', None)
    monkeypatch.setattr(Config, 'LI_BCOOKIE', None)
    monkeypatch.setattr(session_source, 'DEFAULT_CHROME_PROFILE', tmp_path / 'no-profile')
    closed_on_time: list[Browser | BrowserContext] = []
    launches = block_browsers(
        monkeypatch, linkedin.port, time.monotonic() + TEST_TIMEOUT, closed_on_time
    )
    yield launches
    if closed_on_time:
        pytest.fail(f'the browsers were closed after {TEST_TIMEOUT}s')


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> FixedClock:
            return cls(2026, 11, 23, 18, 30, tzinfo=tz)

    monkeypatch.setattr(authenticated_strategy, 'datetime', FixedClock)
    monkeypatch.setattr(posts_strategy, 'datetime', FixedClock)


@pytest.fixture(autouse=True)
def _short_waits_for_posts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake LinkedIn answers a scroll at once, so the end of its results is soon certain."""
    monkeypatch.setattr(posts_strategy, 'SCROLL_TIMEOUT', 0.8)
    monkeypatch.setattr(posts_strategy, 'SCROLL_QUIET_PERIOD', 0.3)
    monkeypatch.setattr(posts_strategy, 'RETRY_SCROLL_PAUSE', 0.1)
    monkeypatch.setattr(posts_strategy, 'THROTTLE_BACKOFF_DELAYS', (0.1, 0.2, 0.3))
