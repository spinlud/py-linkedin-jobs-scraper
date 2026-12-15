"""chrome_path, chrome_args and proxy, from the scraper, sign_in and the command line down to the
browser they launch."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper import login as login_module
from linkedin_jobs_scraper.cli.args import parse_args
from linkedin_jobs_scraper.cli.mapping import build_scraper_kwargs
from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.exceptions import ChromeNotFoundError, ProxyAuthenticationError
from linkedin_jobs_scraper.query import Query
from linkedin_jobs_scraper.utils import browser, session_source
from linkedin_jobs_scraper.utils.browser import BrowserOptions

from .test_cli_events import _feedback
from .test_job_events import FakePage

scraper_module = importlib.import_module('linkedin_jobs_scraper.linkedin_scraper')
main_module = importlib.import_module('linkedin_jobs_scraper.cli.main')

PROXY = 'http://user:secret-pass@proxy.example:8080'
SERVER = 'http://proxy.example:8080'


@pytest.fixture(autouse=True)
def _cookie_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session')
    monkeypatch.setattr(Config, 'LI_RM_COOKIE', None)
    monkeypatch.setattr(Config, 'LI_BCOOKIE', None)
    monkeypatch.setattr(session_source, 'DEFAULT_CHROME_PROFILE', tmp_path / 'no-profile')
    monkeypatch.delenv('LI_PROXY', raising=False)


class ProxyRefusingPage(FakePage):
    async def goto(self, url: str, wait_until: str | None = None) -> None:
        raise ProxyAuthenticationError('The proxy refused its credentials (HTTP 407)')


class RecordedBrowsers:
    def __init__(self, page: FakePage | None = None) -> None:
        self.page = page or FakePage()
        self.options: list[BrowserOptions | None] = []

    @asynccontextmanager
    async def open(
        self,
        headless: bool = True,
        chrome_user_data_dir: str | None = None,
        timeout: float = 20,
        options: BrowserOptions | None = None,
    ) -> AsyncIterator[FakePage]:
        self.options.append(options)
        yield self.page


def test_the_scraper_launches_with_its_chrome_path_args_and_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chrome = tmp_path / 'chrome'
    chrome.write_text('')
    browsers = RecordedBrowsers(ProxyRefusingPage())
    monkeypatch.setattr(scraper_module, 'open_browser', browsers.open)
    scraper = LinkedinScraper(
        chrome_path=str(chrome), chrome_args=['--window-size=1000,700'], proxy=PROXY
    )

    with pytest.raises(ProxyAuthenticationError):
        scraper.scrape_job('1')

    assert browsers.options == [
        BrowserOptions(
            chrome_path=str(chrome),
            chrome_args=('--window-size=1000,700',),
            proxy={'server': SERVER, 'username': 'user', 'password': 'secret-pass'},
        )
    ]


def test_a_refused_proxy_reaches_the_caller_of_run_instead_of_an_empty_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browsers = RecordedBrowsers(ProxyRefusingPage())
    monkeypatch.setattr(scraper_module, 'open_browser', browsers.open)
    scraper = LinkedinScraper(proxy=PROXY)

    with pytest.raises(ProxyAuthenticationError) as raised:
        scraper.run(Query(query='engineer'))

    assert 'secret-pass' not in str(raised.value)


@pytest.mark.parametrize(
    'name', ['chrome_options', 'chrome_executable_path', 'chrome_binary_location']
)
def test_the_selenium_parameters_are_gone(name: str) -> None:
    with pytest.raises(TypeError, match=name):
        LinkedinScraper(**{name: 'x'})  # type: ignore[arg-type]  # a parameter that is gone


@pytest.mark.parametrize('headless', [None, 'false', 0])
def test_the_scraper_refuses_a_headless_that_is_not_a_bool(headless: object) -> None:
    with pytest.raises(ValueError, match='headless'):
        LinkedinScraper(headless=headless)  # type: ignore[arg-type]  # not a bool


def test_the_scraper_refuses_a_flag_it_sets_itself() -> None:
    with pytest.raises(ValueError, match='--user-agent'):
        LinkedinScraper(chrome_args=['--user-agent=Mozilla/5.0'])


def test_the_scraper_refuses_a_bad_proxy_without_echoing_it() -> None:
    with pytest.raises(ValueError, match='proxy') as raised:
        LinkedinScraper(proxy='user:secret-pass@proxy.example')

    assert 'secret-pass' not in str(raised.value)


class RecordedLogin:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def sign_in(
        self,
        chrome_user_data_dir: object = None,
        chrome_path: str | None = None,
        proxy: str | None = None,
    ) -> None:
        self.calls.append({'chrome_path': chrome_path, 'proxy': proxy})


def test_sign_in_launches_with_its_chrome_path_and_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chrome = tmp_path / 'chrome'
    chrome.write_text('')
    browsers = RecordedBrowsers()
    monkeypatch.setattr(login_module, 'open_browser', browsers.open)

    async def no_session(*_args: object) -> None:
        return None

    monkeypatch.setattr(login_module, 'wait_for_session', no_session)
    monkeypatch.setattr(login_module, 'SETTLE_DELAY', 0)

    login_module.sign_in(tmp_path / 'profile', chrome_path=str(chrome), proxy=PROXY)

    assert browsers.options == [BrowserOptions.create(str(chrome), proxy=PROXY)]


def test_sign_in_refuses_a_bad_proxy_before_creating_the_profile(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='proxy'):
        login_module.sign_in(tmp_path / 'profile', proxy='socks5://user:pass@host:1080')

    assert not (tmp_path / 'profile').exists()


def test_cli_passes_chrome_path_and_proxy_to_the_scraper() -> None:
    config = parse_args(['jobs', 'engineer', '--chrome-path', '/opt/chrome', '--proxy', PROXY])

    kwargs = build_scraper_kwargs(config)

    assert kwargs['chrome_path'] == '/opt/chrome'
    assert kwargs['proxy'] == PROXY


def test_cli_reads_the_proxy_from_li_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('LI_PROXY', PROXY)

    assert build_scraper_kwargs(parse_args(['job', '1']))['proxy'] == PROXY
    assert (
        build_scraper_kwargs(parse_args(['job', '1', '--proxy', 'http://other:3128']))['proxy']
        == 'http://other:3128'
    )


def test_cli_without_a_proxy_passes_none() -> None:
    assert build_scraper_kwargs(parse_args(['job', '1']))['proxy'] is None


def test_cli_login_signs_in_with_chrome_path_and_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded = RecordedLogin()
    monkeypatch.setattr(main_module, 'sign_in', recorded.sign_in)
    monkeypatch.setenv('LI_PROXY', PROXY)

    main_module.main(
        ['login', '--chrome-profile', str(tmp_path), '--chrome-path', '/opt/chrome', '--no-color']
    )

    assert recorded.calls == [{'chrome_path': '/opt/chrome', 'proxy': PROXY}]
    captured = capsys.readouterr()
    assert SERVER in captured.out
    assert 'secret-pass' not in captured.out + captured.err


def test_cli_announces_the_proxy_without_its_credentials() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.announce(parse_args(['job', '1', '--proxy', PROXY]))

    assert f'proxy={SERVER}' in stream.getvalue()
    assert 'secret-pass' not in stream.getvalue()


def test_cli_reports_a_bad_proxy_without_echoing_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main_module.main(['job', '1', '--proxy', 'user:secret-pass@host', '--no-color'])
    captured = capsys.readouterr()

    assert exit_code != 0
    assert 'proxy' in captured.err
    assert 'secret-pass' not in captured.out + captured.err


def test_an_interactive_login_signs_in_through_the_proxy_of_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = tmp_path / 'profile'
    sessions: list[tuple[object, BrowserOptions | None]] = []

    async def ensure_session(chrome_user_data_dir: object, options: BrowserOptions | None) -> bool:
        sessions.append((chrome_user_data_dir, options))
        return False

    monkeypatch.setattr(scraper_module, 'ensure_session', ensure_session)
    scraper = LinkedinScraper(
        chrome_user_data_dir=str(profile), interactive_login=True, proxy=PROXY
    )

    with pytest.raises(RuntimeError, match='Interactive login'):
        scraper.scrape_job('1')

    assert sessions == [(str(profile), BrowserOptions.create(proxy=PROXY))]


def test_a_chrome_path_that_does_not_exist_raises_chrome_not_found(tmp_path: Path) -> None:
    missing = tmp_path / 'missing-chrome'
    with pytest.raises(ChromeNotFoundError) as raised:
        LinkedinScraper(chrome_path=str(missing))
    assert str(missing) in str(raised.value)
    assert 'chrome_path' in str(raised.value)


def test_a_missing_default_chrome_raises_chrome_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = "Chromium distribution 'chrome' is not found at /opt/google/chrome/chrome"

    class FailingChromium:
        async def launch(self, **_kwargs: object) -> None:
            raise browser.Error(message)

    class FailingPlaywright:
        chromium = FailingChromium()

    class PlaywrightManager:
        async def __aenter__(self) -> FailingPlaywright:
            return FailingPlaywright()

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(browser, 'async_playwright', PlaywrightManager)
    monkeypatch.setattr(browser, '_masked_user_agents', {})

    async def open_headless() -> None:
        async with browser.open_browser(headless=True):
            pass

    with pytest.raises(ChromeNotFoundError, match='Google Chrome was not found'):
        asyncio.run(open_headless())
