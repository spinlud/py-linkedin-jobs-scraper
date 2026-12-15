"""A Google Chrome that is not installed, reported as ChromeNotFoundError."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

import pytest

from linkedin_jobs_scraper import linkedin_scraper as scraper_module
from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import Events
from linkedin_jobs_scraper.exceptions import ChromeNotFoundError
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.utils import browser
from linkedin_jobs_scraper.utils.browser import (
    Error,
    _missing_chrome,
    open_browser,
    resolve_masked_user_agent,
)
from tests.unit.test_interrupts import install_playwright

# The module, which the package shadows with its main function
main_module = importlib.import_module('linkedin_jobs_scraper.cli.main')

DEFAULT_CHROME = '/opt/google/chrome/chrome'
# Patchright's messages, with the log and banner it follows the first line with
MISSING_CHANNEL = (
    f"Chromium distribution 'chrome' is not found at {DEFAULT_CHROME}\n"
    'Run "patchright install chrome"'
)
MISSING_EXECUTABLE = (
    "BrowserType.launch_persistent_context: Failed to launch chromium because executable doesn't "
    'exist at /nope/chrome\n=== logs ==='
)


@pytest.fixture(autouse=True)
def _unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, '_masked_user_agents', {})


@pytest.mark.parametrize(
    ('message', 'path'),
    [
        (MISSING_CHANNEL, DEFAULT_CHROME),
        ("Chromium distribution 'chrome' is not found", None),
        (MISSING_EXECUTABLE, '/nope/chrome'),
    ],
)
def test_a_launch_without_chrome_becomes_chrome_not_found(message: str, path: str | None) -> None:
    missing = _missing_chrome(Error(message))

    assert isinstance(missing, ChromeNotFoundError)
    assert isinstance(missing, FileNotFoundError)
    where = f' at {path}.' if path else '.'
    assert str(missing) == (
        f'Google Chrome was not found{where} Install Google Chrome, or pass chrome_path '
        '(--chrome-path)'
    )


def test_any_other_launch_failure_is_left_alone() -> None:
    assert _missing_chrome(Error('Chrome failed to start')) is None


class MissingChromium:
    def __init__(self) -> None:
        self.launches = 0

    async def launch(self, **_kwargs: object) -> None:
        self.launches += 1
        raise Error(MISSING_CHANNEL)


class MissingPlaywright:
    def __init__(self) -> None:
        self.chromium = MissingChromium()


def test_the_user_agent_probe_raises_when_chrome_is_not_installed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    playwright = MissingPlaywright()

    for _ in range(2):
        with pytest.raises(ChromeNotFoundError, match=DEFAULT_CHROME) as raised:
            asyncio.run(resolve_masked_user_agent(playwright, None, ()))  # type: ignore[arg-type]  # a fake playwright
        assert isinstance(raised.value.__cause__, Error)

    # Nothing cached: each run looks for Chrome again
    assert playwright.chromium.launches == 2
    assert browser._masked_user_agents == {}
    assert 'User-Agent' not in caplog.text


def test_open_browser_raises_when_chrome_is_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chromium = install_playwright(monkeypatch)

    async def launch_persistent_context(_user_data_dir: str, **_kwargs: object) -> None:
        raise Error(MISSING_CHANNEL)

    monkeypatch.setattr(chromium, 'launch_persistent_context', launch_persistent_context)

    async def launch() -> None:
        async with open_browser(headless=False):
            pass

    with pytest.raises(ChromeNotFoundError, match=DEFAULT_CHROME) as raised:
        asyncio.run(launch())
    assert isinstance(raised.value.__cause__, Error)


def test_open_browser_leaves_other_launch_failures_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chromium = install_playwright(monkeypatch)

    async def launch_persistent_context(_user_data_dir: str, **_kwargs: object) -> None:
        raise Error('Chrome failed to start')

    monkeypatch.setattr(chromium, 'launch_persistent_context', launch_persistent_context)

    async def launch() -> None:
        async with open_browser(headless=False):
            pass

    with pytest.raises(Error, match='Chrome failed to start'):
        asyncio.run(launch())


class _NoChrome:
    """open_browser on a machine without Google Chrome."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    async def __aenter__(self) -> None:
        raise ChromeNotFoundError(
            f'Google Chrome was not found at {DEFAULT_CHROME}. Install Google Chrome, or pass '
            'chrome_path (--chrome-path)'
        )

    async def __aexit__(self, *_exc: object) -> None:
        pass


@pytest.fixture
def _without_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.delenv('LI_PROXY', raising=False)
    monkeypatch.setattr(scraper_module, 'open_browser', _NoChrome)


@pytest.mark.usefixtures('_without_chrome')
def test_run_raises_chrome_not_found_without_an_error_event() -> None:
    scraper = LinkedinScraper()
    errors: list[str] = []
    scraper.on(Events.ERROR, errors.append)

    with pytest.raises(ChromeNotFoundError):
        scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'])))

    assert errors == []


@pytest.mark.usefixtures('_without_chrome')
def test_cli_jobs_reports_chrome_not_found_in_one_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main_module.main(['jobs', 'engineer', '--limit', '1', '--no-color'])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert f'error: Google Chrome was not found at {DEFAULT_CHROME}' in captured.err
    assert 'Traceback' not in captured.out + captured.err
    assert 'patchright install' not in captured.err


def test_cli_login_reports_chrome_not_found_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def sign_in(*_args: object, **_kwargs: object) -> None:
        raise ChromeNotFoundError(
            'Google Chrome was not found. Install Google Chrome, or pass chrome_path (--chrome-path)'
        )

    monkeypatch.delenv('LI_PROXY', raising=False)
    monkeypatch.setattr(main_module, 'sign_in', sign_in)

    exit_code = main_module.main(
        ['login', '--chrome-user-data-dir', str(tmp_path / 'profile'), '--no-color']
    )
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.err.strip() == (
        'error: Google Chrome was not found. Install Google Chrome, or pass chrome_path '
        '(--chrome-path)'
    )
