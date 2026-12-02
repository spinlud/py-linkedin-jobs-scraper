"""The User-Agent a headless browser is launched with, and the flags it is launched with."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper.utils import browser
from linkedin_jobs_scraper.utils.browser import (
    Error,
    launch_args,
    resolve_masked_user_agent,
    without_headless_token,
)

HEADLESS_USER_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
    'HeadlessChrome/154.0.0.0 Safari/537.36'
)
MASKED_USER_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/154.0.0.0 Safari/537.36'
)


class FakeProbePage:
    def __init__(self, user_agent: str) -> None:
        self.user_agent = user_agent

    async def evaluate(self, script: str, arg: object = None) -> object:
        assert 'navigator.userAgent' in script
        return self.user_agent


class FakeProbeBrowser:
    def __init__(self, user_agent: str) -> None:
        self.user_agent = user_agent
        self.closed = False

    async def new_page(self) -> FakeProbePage:
        return FakeProbePage(self.user_agent)

    async def close(self) -> None:
        self.closed = True


class FakeChromium:
    """Launches browsers answering a headless User-Agent, after failing the first `failures`."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.launches: list[dict[str, object]] = []
        self.browsers: list[FakeProbeBrowser] = []

    async def launch(self, **kwargs: object) -> FakeProbeBrowser:
        self.launches.append(kwargs)
        if len(self.launches) <= self.failures:
            raise Error('Chrome failed to start')
        launched = FakeProbeBrowser(HEADLESS_USER_AGENT)
        self.browsers.append(launched)
        return launched


class FakePlaywright:
    def __init__(self, failures: int = 0) -> None:
        self.chromium = FakeChromium(failures)


@pytest.fixture(autouse=True)
def _unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, '_masked_user_agents', {})


def _resolve(
    playwright: FakePlaywright, chrome_path: str | None = None, chrome_args: tuple[str, ...] = ()
) -> str | None:
    return asyncio.run(resolve_masked_user_agent(playwright, chrome_path, chrome_args))  # type: ignore[arg-type]  # a fake playwright


def test_the_headless_token_is_replaced_with_the_browser_one() -> None:
    assert without_headless_token(HEADLESS_USER_AGENT) == MASKED_USER_AGENT


@pytest.mark.parametrize('answer', [MASKED_USER_AGENT, '', None])
def test_a_user_agent_without_the_headless_token_is_left_alone(answer: object) -> None:
    assert without_headless_token(answer) is None


def test_the_user_agent_is_probed_once_per_process() -> None:
    playwright = FakePlaywright()

    assert _resolve(playwright) == MASKED_USER_AGENT
    assert _resolve(playwright) == MASKED_USER_AGENT

    assert playwright.chromium.launches == [{'channel': 'chrome', 'headless': True, 'args': []}]
    assert [probe.closed for probe in playwright.chromium.browsers] == [True]


def test_the_user_agent_is_probed_on_the_chrome_the_run_uses() -> None:
    playwright = FakePlaywright()

    _resolve(playwright, '/opt/chrome/chrome')
    _resolve(playwright, '/opt/chrome/chrome')
    _resolve(playwright)

    assert playwright.chromium.launches == [
        {'executable_path': '/opt/chrome/chrome', 'headless': True, 'args': []},
        {'channel': 'chrome', 'headless': True, 'args': []},
    ]


def test_the_user_agent_is_probed_with_the_flags_the_run_starts_chrome_with() -> None:
    playwright = FakePlaywright()

    _resolve(playwright, chrome_args=('--no-zygote',))

    assert playwright.chromium.launches == [
        {'channel': 'chrome', 'headless': True, 'args': ['--no-zygote']}
    ]


def test_the_user_agent_is_probed_again_for_other_flags() -> None:
    playwright = FakePlaywright()

    _resolve(playwright, chrome_args=('--no-zygote',))
    _resolve(playwright, chrome_args=('--no-zygote',))
    _resolve(playwright)

    assert [launch['args'] for launch in playwright.chromium.launches] == [['--no-zygote'], []]


def test_a_probe_that_fails_is_tried_again() -> None:
    playwright = FakePlaywright(failures=1)

    assert _resolve(playwright) is None
    assert _resolve(playwright) == MASKED_USER_AGENT

    assert len(playwright.chromium.launches) == 2


def test_the_user_agent_flag_is_passed_only_with_a_user_agent() -> None:
    assert f'--user-agent={MASKED_USER_AGENT}' in launch_args(MASKED_USER_AGENT)
    for user_agent in (None, ''):
        assert not any(arg.startswith('--user-agent') for arg in launch_args(user_agent))


@pytest.mark.parametrize('user_agent', [None, MASKED_USER_AGENT])
def test_pages_are_asked_for_in_english(user_agent: str | None) -> None:
    assert '--lang=en-GB' in launch_args(user_agent)


@pytest.mark.parametrize('user_agent', [None, MASKED_USER_AGENT])
def test_web_security_and_automation_flags_are_left_to_patchright(user_agent: str | None) -> None:
    assert not any(
        'disable-web-security' in arg or 'automation' in arg.lower()
        for arg in launch_args(user_agent)
    )
