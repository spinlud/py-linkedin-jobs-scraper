"""The browser: the installed Chrome, driven through Patchright.

This is the one module that imports Patchright. Patchright keeps Playwright's API, so the rest
of the package uses the names re-exported here, and plain Playwright is an import change away,
at the cost of the stealth patches.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict
from urllib.parse import unquote, urlsplit

from patchright.async_api import (
    BrowserContext,
    Error,
    Page,
    Playwright,
    ProxySettings,
    Response,
    async_playwright,
)

from ..exceptions import ChromeNotFoundError, ProxyAuthenticationError
from .logger import debug, warn
from .page_script import as_str, run_script

__all__ = [
    'BrowserContext',
    'BrowserOptions',
    'Error',
    'Page',
    'Response',
    'navigate',
    'open_browser',
]

# The error Chrome reports for a response it replaced with its own error page, which still
# reports the response's status
RESPONSE_ERROR_PAGE = 'net::ERR_HTTP_RESPONSE_CODE_FAILURE'

# Chrome advertises its headless mode in the User-Agent, both in the HTTP header and in
# navigator.userAgent. LinkedIn sees that token on every request carrying the session
# cookie, so it is replaced with the regular browser one.
HEADLESS_USER_AGENT_TOKEN = 'HeadlessChrome/'
BROWSER_USER_AGENT_TOKEN = 'Chrome/'

WINDOW_WIDTH = 1472
WINDOW_HEIGHT = 828

# What Patchright's driver says when the Chrome to launch is not there: the installed Google
# Chrome (channel 'chrome'), or an executable_path that is gone
MISSING_CHANNEL = re.compile(
    r"Chromium distribution 'chrome' is not found(?: at (.+))?$", re.MULTILINE
)
MISSING_EXECUTABLE = re.compile(
    r"Failed to launch \S+ because executable doesn't exist at (.+)$", re.MULTILINE
)

# Headless Chrome reports an 800x600 screen whatever the window size; this is the one it reports
# instead
HEADLESS_SCREEN = '--screen-info={1920x1080}'

# The --disable-features value Patchright passes by default. It is removed by exact match, and
# DISABLE_FEATURES, passed last, wins over it anyway if a Patchright release changes it.
PATCHRIGHT_DISABLE_FEATURES = (
    '--disable-features=AvoidUnnecessaryBeforeUnloadCheckSync,DestroyProfileOnBrowserClose,'
    'DialMediaRouteProvider,GlobalMediaControls,HttpsUpgrades,LensOverlay,PaintHolding,'
    'ThirdPartyStoragePartitioning,BlockOriginHeaderModificationOnRedirect,'
    'AvoidCorsURLLoaderRestartOnRedirect,Translate,AutoDeElevate,OptimizationHints,'
    'NetworkTimeServiceQuerying,AimEnabled,msForceBrowserSignIn,'
    'msEdgeUpdateLaunchServicesPreferredVersion'
)

# Patchright's list with storage partitioning left on, as in a person's Chrome
DISABLE_FEATURES = '--disable-features=' + ','.join(
    feature
    for feature in PATCHRIGHT_DISABLE_FEATURES.removeprefix('--disable-features=').split(',')
    if feature != 'ThirdPartyStoragePartitioning'
)

# Chrome flags a caller may not pass, each with what sets it instead
REFUSED_CHROME_ARGS = {
    '--user-data-dir': 'use chrome_user_data_dir',
    '--headless': 'use headless',
    '--user-agent': 'the package masks the User-Agent itself',
    '--proxy-server': 'use proxy',
    '--lang': 'Chrome is kept in English for its own and logged-out pages',
    '--enable-automation': 'it shows the browser is automated',
    # Chrome keeps the last value, which would drop AutomationControlled from Patchright's list
    '--disable-blink-features': 'it would remove the one that hides navigator.webdriver',
    '--password-store': 'the signed-in profile is read with the basic store',
    # Patchright drives Chrome over its own pipe; another endpoint is one more way in
    '--remote-debugging-port': 'it opens a DevTools endpoint pages can probe',
    '--remote-debugging-address': 'it opens a DevTools endpoint pages can probe',
    '--remote-debugging-pipe': 'Patchright drives Chrome over its own pipe',
}

PROXY_SCHEMES = ('http', 'https', 'socks4', 'socks5')
PROXY_FORMAT = 'a URL with a scheme, a host and a port, such as http://user:pass@host:8080'

# The status of a response the proxy sent instead of the page, refusing its credentials
PROXY_AUTHENTICATION_REQUIRED = 407

# Resolving the User-Agent costs a browser start, so it is done once per process, Chrome binary
# and set of caller flags, '' standing for the installed Chrome
_masked_user_agents: dict[tuple[str, tuple[str, ...]], str | None] = {}


def parse_proxy(url: str) -> ProxySettings:
    """
    Turn a proxy URL into the server and credentials Chrome is given

    The URL is never part of an error, as it may carry a password.

    :param url: str such as http://user:pass@host:8080, the credentials percent-encoded
    :return: ProxySettings
    :raises ValueError: for a URL without a known scheme, a host or a port, and for a SOCKS
        proxy with credentials, which Chrome cannot authenticate to
    """

    if not isinstance(url, str):
        raise ValueError(f'Input parameter proxy must be {PROXY_FORMAT}')

    parts = urlsplit(url)

    try:
        port = parts.port
    except ValueError:
        port = None

    if parts.scheme not in PROXY_SCHEMES or not parts.hostname or port is None:
        raise ValueError(f'Input parameter proxy must be {PROXY_FORMAT}')

    host = f'[{parts.hostname}]' if ':' in parts.hostname else parts.hostname
    proxy = ProxySettings(server=f'{parts.scheme}://{host}:{port}')

    if parts.username is None and parts.password is None:
        return proxy

    if parts.scheme.startswith('socks'):
        raise ValueError(
            'Input parameter proxy cannot carry credentials for a SOCKS proxy: Chrome cannot '
            'authenticate to one'
        )

    proxy['username'] = unquote(parts.username or '')
    proxy['password'] = unquote(parts.password or '')
    return proxy


def _check_chrome_args(chrome_args: Sequence[str]) -> tuple[str, ...]:
    """
    Refuse the flags the package sets itself
    :param chrome_args: Sequence[str]
    :return: tuple[str, ...]
    """

    if isinstance(chrome_args, str) or not all(isinstance(arg, str) for arg in chrome_args):
        raise ValueError('Input parameter chrome_args must be a list of str')

    for arg in chrome_args:
        # Chrome reads a switch after one dash or two, and after a slash on Windows, where it
        # also ignores the case of its name
        switch = arg.split('=', 1)[0].lower()
        name = '--' + switch.lstrip('/' if sys.platform == 'win32' else '-').lstrip('-')
        if name in REFUSED_CHROME_ARGS:
            raise ValueError(
                f'Input parameter chrome_args cannot hold {name}: {REFUSED_CHROME_ARGS[name]}'
            )

    return tuple(chrome_args)


def chrome_not_found(path: str | None) -> ChromeNotFoundError:
    """
    The error for a Chrome that is not there, saying how to point the package at one
    :param path: str | None where Chrome was looked for, None when unknown
    :return: ChromeNotFoundError
    """

    where = f' at {path}' if path else ''
    return ChromeNotFoundError(
        f'Google Chrome was not found{where}. '
        'Install Google Chrome, or pass chrome_path (--chrome-path)'
    )


def _missing_chrome(e: Error) -> ChromeNotFoundError | None:
    """
    The package's own error for a launch that failed because Chrome is not there
    :param e: Error what Patchright raised
    :return: ChromeNotFoundError, or None for any other failure
    """

    for pattern in (MISSING_CHANNEL, MISSING_EXECUTABLE):
        found = pattern.search(e.message or '')
        if found:
            return chrome_not_found(found.group(1))

    return None


@dataclass(frozen=True)
class BrowserOptions:
    """The Chrome a caller asked for: its binary, its extra flags and its proxy."""

    chrome_path: str | None = None
    chrome_args: tuple[str, ...] = ()
    # Out of the repr, as it carries the proxy password
    proxy: ProxySettings | None = field(default=None, repr=False)

    @classmethod
    def create(
        cls,
        chrome_path: str | None = None,
        chrome_args: Sequence[str] | None = None,
        proxy: str | None = None,
    ) -> BrowserOptions:
        """
        Check the parameters of the public API and turn them into options
        :param chrome_path: str | None the Chrome binary, None for the installed Chrome
        :param chrome_args: Sequence[str] | None flags passed after the package's own
        :param proxy: str | None a proxy URL, see parse_proxy
        :return: BrowserOptions
        :raises ValueError: for a parameter that cannot be used
        :raises ChromeNotFoundError: for a chrome_path that does not exist
        """

        if chrome_path is not None and not isinstance(chrome_path, str):
            raise ValueError('Input parameter chrome_path must be of type str')

        expanded = str(Path(chrome_path).expanduser()) if chrome_path else None
        if expanded is not None and not Path(expanded).exists():
            raise chrome_not_found(expanded)

        return cls(
            chrome_path=expanded,
            chrome_args=_check_chrome_args(chrome_args or ()),
            proxy=parse_proxy(proxy) if proxy is not None else None,
        )

    @property
    def proxy_server(self) -> str | None:
        """The proxy without its credentials, the only part of it ever shown"""
        return self.proxy['server'] if self.proxy else None


class LaunchOptions(TypedDict, total=False):
    """The keyword arguments of launch_persistent_context the package passes"""

    channel: str
    executable_path: str
    headless: bool
    no_viewport: bool
    accept_downloads: bool
    chromium_sandbox: bool
    ignore_default_args: list[str]
    args: list[str]
    proxy: ProxySettings


def can_sandbox() -> bool:
    """
    Return False where Chrome refuses to start sandboxed: on Linux as root
    :return: bool
    """

    return not (sys.platform == 'linux' and os.geteuid() == 0)


def without_headless_token(answer: object) -> str | None:
    """
    Replace the headless token in what the browser answered for its User-Agent
    :param answer: object
    :return: str, or None when there is no token to replace
    """

    user_agent = as_str(answer or '', 'userAgent')

    if HEADLESS_USER_AGENT_TOKEN not in user_agent:
        return None

    return user_agent.replace(HEADLESS_USER_AGENT_TOKEN, BROWSER_USER_AGENT_TOKEN)


async def resolve_masked_user_agent(
    playwright: Playwright, chrome_path: str | None = None, chrome_args: Sequence[str] = ()
) -> str | None:
    """
    Learn the browser's own User-Agent and return it without the headless token

    Costs one short lived headless browser, once per process, Chrome binary and set of flags, because the value is only
    knowable by asking the browser and it has to be known before the real one is launched:
    passed as --user-agent, it covers every page, worker and tab the browser opens, and the
    Sec-CH-UA headers keep Chrome's own brands. A resolved answer is cached; a failure is not,
    so it can be retried.

    :param playwright: Playwright
    :param chrome_path: str | None the Chrome binary, None for the installed Chrome
    :param chrome_args: Sequence[str] the caller's flags, which a Chrome may need to start at all
    :return: str the masked User-Agent, or None if there is nothing to mask
    :raises ChromeNotFoundError: when the Chrome to probe is not there
    """

    key = (chrome_path or '', tuple(chrome_args))

    if key in _masked_user_agents:
        return _masked_user_agents[key]

    try:
        browser = await (
            playwright.chromium.launch(
                executable_path=chrome_path, headless=True, args=list(chrome_args)
            )
            if chrome_path
            else playwright.chromium.launch(channel='chrome', headless=True, args=list(chrome_args))
        )
        try:
            page = await browser.new_page()
            # navigator.userAgent is readable on the blank page a browser starts on
            user_agent = await run_script(page, '() => navigator.userAgent')
        finally:
            # A failure to close must not replace the one on its way out, an interrupt above all
            try:
                await browser.close()
            except Error as e:
                debug('Failed to close the User-Agent probe', _first_line(e))
    except (Error, asyncio.TimeoutError) as e:
        missing = _missing_chrome(e) if isinstance(e, Error) else None
        if missing is not None:
            raise missing from e
        # Left unresolved on purpose, so a later launch tries again: a browser that cannot
        # start at all fails the run anyway, and caching one transient failure would drop the
        # masking for the whole process
        warn('Failed to resolve the browser User-Agent, headless runs will announce themselves', e)
        return None

    masked = without_headless_token(user_agent)
    _masked_user_agents[key] = masked

    if masked is not None:
        debug('Resolved masked User-Agent', masked)

    return masked


def launch_args(user_agent: str | None, headless: bool = True) -> list[str]:
    """
    The Chrome flags passed on top of Patchright's own, before the caller's
    :param user_agent: str | None the masked User-Agent, None to leave Chrome's
    :param headless: bool
    :return: list[str]
    """

    args = [
        # English for Chrome's own pages and LinkedIn's logged out ones. A signed in page follows
        # the account's language setting whatever this flag says.
        '--lang=en-GB',
        f'--window-size={WINDOW_WIDTH},{WINDOW_HEIGHT}',
    ]

    if user_agent:
        args.append(f'--user-agent={user_agent}')

    if headless:
        # A window shows on a real screen, which reports itself
        args.append(HEADLESS_SCREEN)

    return args


def launch_options(
    options: BrowserOptions, headless: bool, user_agent: str | None, sandbox: bool
) -> LaunchOptions:
    """
    What launch_persistent_context is given
    :param options: BrowserOptions
    :param headless: bool
    :param user_agent: str | None the masked User-Agent, None to leave Chrome's
    :param sandbox: bool whether Chrome can start sandboxed, see can_sandbox
    :return: LaunchOptions
    """

    launch = LaunchOptions(
        headless=headless,
        # The window's own size, with no emulated viewport or screen over it
        no_viewport=True,
        accept_downloads=False,
        # Pages cannot see it, but the browser follows apply links to any site with the
        # signed-in profile on disk
        chromium_sandbox=sandbox,
        ignore_default_args=[PATCHRIGHT_DISABLE_FEATURES],
        # Chrome keeps the last value of a repeated switch, so the caller's flags come after the
        # package's and the feature list
        args=[*launch_args(user_agent, headless), DISABLE_FEATURES, *options.chrome_args],
    )

    if options.chrome_path:
        launch['executable_path'] = options.chrome_path
    else:
        launch['channel'] = 'chrome'

    if options.proxy is not None:
        launch['proxy'] = options.proxy

    return launch


def _first_line(e: Error) -> str:
    """
    The first line of a browser error, which can have no message at all
    :param e: Error
    :return: str
    """

    return e.message.splitlines()[0] if e.message else type(e).__name__


async def _close(context: BrowserContext) -> None:
    """
    Close the browser; a failure is logged, as the driver stopping right after ends the browser
    anyway
    :param context: BrowserContext
    :return: None
    """

    try:
        await context.close()
    except Error as e:
        debug('Failed to close the browser', _first_line(e))


@asynccontextmanager
async def open_browser(
    headless: bool = True,
    chrome_user_data_dir: str | None = None,
    timeout: float = 20,
    options: BrowserOptions | None = None,
) -> AsyncIterator[Page]:
    """
    Launch the installed Chrome and close it however its use ends, cancellation included

    Patchright's driver starts and stops with the browser, so nothing outlives the block.

    :param headless: bool
    :param chrome_user_data_dir: str | None the profile; None runs on a temporary one Patchright
        removes on close
    :param timeout: float seconds a navigation may take to get a response
    :param options: BrowserOptions | None the Chrome binary, extra flags and proxy
    :return: the browser's first page
    :raises ChromeNotFoundError: when the Chrome to launch is not there
    """

    # Chrome locks the directory, so a profile cannot be shared by two live browsers.
    profile_dir = (
        Path(chrome_user_data_dir).expanduser().resolve() if chrome_user_data_dir else None
    )
    if profile_dir is not None:
        lock = profile_dir / 'SingletonLock'
        if lock.is_symlink() or lock.exists():
            raise Error(
                f'Chrome profile is locked ({lock}): another Chrome process is using {profile_dir}'
            )

    async with async_playwright() as playwright:
        options = options or BrowserOptions()
        user_agent = (
            await resolve_masked_user_agent(playwright, options.chrome_path, options.chrome_args)
            if headless
            else None
        )

        user_data_dir = str(profile_dir) if profile_dir is not None else ''

        try:
            context = await playwright.chromium.launch_persistent_context(
                user_data_dir, **launch_options(options, headless, user_agent, can_sandbox())
            )
        except Error as e:
            missing = _missing_chrome(e)
            if missing is None:
                raise
            raise missing from e

        try:
            page = context.pages[0] if context.pages else await context.new_page()
            page.set_default_navigation_timeout(timeout * 1000)
            yield page
        except BaseException:
            debug('Closing the browser')
            try:
                # Shielded, so a second cancellation cannot leave the browser running
                await asyncio.shield(_close(context))
            # ruff: ignore[BLE001] a failure to close must not replace the one on its way out
            except Exception:
                pass
            raise

        debug('Closing the browser')
        await asyncio.shield(_close(context))


async def navigate(page: Page, url: str) -> None:
    """
    Open a url, returning as soon as its response starts to arrive

    The page is not waited for: what a caller needs from it is waited for by the caller. A
    response Chrome replaces with its own error page, such as the HTTP 429 with an empty body
    LinkedIn answers a fast run with, is not an error here: the page on screen still reports
    its status, and the caller reads it from there. Any other failure is raised: a navigation
    that times out or is aborted leaves the previous page on screen, which no caller may take
    for the one it asked for. So is a proxy refusing its credentials, whose error page would
    otherwise read as a page without jobs.

    :param page: Page
    :param url: str
    :return: None
    :raises ProxyAuthenticationError: when the proxy answers 407
    """

    statuses: list[int] = []

    def on_response(response: Response) -> None:
        if response.request.is_navigation_request() and response.frame == page.main_frame:
            statuses.append(response.status)

    page.on('response', on_response)
    try:
        await page.goto(url, wait_until='commit')
    except Error as e:
        if RESPONSE_ERROR_PAGE not in e.message:
            raise
        if PROXY_AUTHENTICATION_REQUIRED in statuses:
            raise ProxyAuthenticationError(
                'The proxy refused its credentials (HTTP 407): check the user and password of proxy'
            ) from e
        debug('The navigation ended on an error page', url, e.message.splitlines()[0])
    finally:
        page.remove_listener('response', on_response)
