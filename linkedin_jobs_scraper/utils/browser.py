"""The browser: the installed Chrome, driven through Patchright.

This is the one module that imports Patchright. Patchright keeps Playwright's API, so the rest
of the package uses the names re-exported here, and plain Playwright is an import change away,
at the cost of the stealth patches.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from patchright.async_api import BrowserContext, Error, Page, Playwright, async_playwright
from patchright.async_api import TimeoutError as PlaywrightTimeoutError

from .logger import debug, warn
from .page_script import as_str, run_script

__all__ = [
    'BrowserContext',
    'Error',
    'Page',
    'navigate',
    'open_browser',
]

# Chrome advertises its headless mode in the User-Agent, both in the HTTP header and in
# navigator.userAgent. LinkedIn sees that token on every request carrying the session
# cookie, so it is replaced with the regular browser one.
HEADLESS_USER_AGENT_TOKEN = 'HeadlessChrome/'
BROWSER_USER_AGENT_TOKEN = 'Chrome/'

WINDOW_WIDTH = 1472
WINDOW_HEIGHT = 828

# Resolving the User-Agent costs a browser start, so it is done once per process
_masked_user_agent: str | None = None
_is_user_agent_resolved = False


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


async def resolve_masked_user_agent(playwright: Playwright) -> str | None:
    """
    Learn the browser's own User-Agent and return it without the headless token

    Costs one short lived headless browser, once per process, because the value is only
    knowable by asking the browser and it has to be known before the real one is launched:
    passed as --user-agent, it covers every page, worker and tab the browser opens, and the
    Sec-CH-UA headers keep Chrome's own brands. A resolved answer is cached; a failure is not,
    so it can be retried.

    :param playwright: Playwright
    :return: str the masked User-Agent, or None if there is nothing to mask
    """

    # ruff: ignore[PLW0603] one answer per process, kept only once the browser has given it
    global _masked_user_agent, _is_user_agent_resolved

    if _is_user_agent_resolved:
        return _masked_user_agent

    try:
        browser = await playwright.chromium.launch(channel='chrome', headless=True)
        try:
            page = await browser.new_page()
            # navigator.userAgent is readable on the blank page a browser starts on
            user_agent = await run_script(page, '() => navigator.userAgent')
        finally:
            await browser.close()
    except (Error, asyncio.TimeoutError) as e:
        # Left unresolved on purpose, so a later launch tries again: a browser that cannot
        # start at all fails the run anyway, and caching one transient failure would drop the
        # masking for the whole process
        warn('Failed to resolve the browser User-Agent, headless runs will announce themselves', e)
        return None

    _is_user_agent_resolved = True
    _masked_user_agent = without_headless_token(user_agent)

    if _masked_user_agent is not None:
        debug('Resolved masked User-Agent', _masked_user_agent)

    return _masked_user_agent


def launch_args(user_agent: str | None) -> list[str]:
    """
    The Chrome flags passed on top of Patchright's own
    :param user_agent: str | None the masked User-Agent, None to leave Chrome's
    :return: list[str]
    """

    args = [
        # "Promoted", "Easy Apply" and the labels the selectors anchor on are matched in English
        '--lang=en-GB',
        f'--window-size={WINDOW_WIDTH},{WINDOW_HEIGHT}',
    ]

    if user_agent:
        args.append(f'--user-agent={user_agent}')

    return args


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
        debug('Failed to close the browser', e.message.splitlines()[0])


@asynccontextmanager
async def open_browser(
    headless: bool = True, chrome_user_data_dir: str | None = None, timeout: float = 20
) -> AsyncIterator[Page]:
    """
    Launch the installed Chrome and close it however its use ends, cancellation included

    Patchright's driver starts and stops with the browser, so nothing outlives the block.

    :param headless: bool
    :param chrome_user_data_dir: str | None the profile; None runs on a temporary one Patchright
        removes on close
    :param timeout: float seconds a navigation may take to get a response
    :return: the browser's first page
    """

    async with async_playwright() as playwright:
        user_agent = await resolve_masked_user_agent(playwright) if headless else None

        # Chrome locks the directory, so a profile cannot be shared by two live browsers
        user_data_dir = (
            str(Path(chrome_user_data_dir).expanduser().resolve()) if chrome_user_data_dir else ''
        )

        context = await playwright.chromium.launch_persistent_context(
            user_data_dir,
            channel='chrome',
            headless=headless,
            # The window's own size, with no emulated viewport or screen over it
            no_viewport=True,
            args=launch_args(user_agent),
        )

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
    its status, and the caller reads it from there. Neither is a response that does not start
    within the navigation timeout: the caller's wait for its page fails as for a page that
    never renders. Any other failure, the browser closing among them, is raised.

    :param page: Page
    :param url: str
    :return: None
    """

    try:
        await page.goto(url, wait_until='commit')
    except PlaywrightTimeoutError as e:
        debug('The navigation got no response in time', url, e.message.splitlines()[0])
    except Error as e:
        if 'net::ERR_' not in e.message:
            raise
        debug('The navigation ended on an error page', url, e.message.splitlines()[0])
