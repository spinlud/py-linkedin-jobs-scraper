"""One time interactive login into a Chrome profile the scraper reuses across runs.

    lijs login                                 # the default profile, ~/.lijs/chrome-profile
    lijs login --chrome-profile ~/my-profile   # any other profile

Opens a visible browser on the sign in page and waits for the session to appear. The
password is typed by the person running the command, into the browser: nothing here reads,
stores or transmits it.

Ticking "Keep me logged in" is what makes the profile durable. It leaves LinkedIn's remember
me cookie in the profile, which outlives the session cookie by a long way and lets the
scraper sign back in on its own once the session cookie is retired. It is unavailable on
accounts with two factor authentication enabled.
"""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from .strategies.authenticated_strategy import Selectors
from .utils.browser import BrowserOptions, Page, navigate, open_browser
from .utils.browser_errors import BROWSER_ERRORS
from .utils.constants import HOME_URL
from .utils.event_loop import require_no_running_loop
from .utils.logger import info, warn
from .utils.page_script import Deadline, run_script
from .utils.session import (
    BROWSER_ID_COOKIE_NAME,
    REMEMBER_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    get_session_cookie,
    is_sign_in_path,
    read_cookie,
    wait_for_linkedin,
)
from .utils.session_source import (
    create_profile_dir,
    default_chrome_profile,
    remove_created_profile_dirs,
    resolve_login_profile,
)

if TYPE_CHECKING:
    from .cli.color import Colorizer

LOGIN_URL = 'https://www.linkedin.com/login'

# Long enough for a password manager, a two factor prompt and the consent interstitials
# LinkedIn interposes after a fresh sign in.
LOGIN_TIMEOUT = 600

POLL_INTERVAL = 1

# How long LinkedIn gets to set the cookies of a profile that is already signed in
SETTLE_DELAY = 3

CHECK_FAILED_MESSAGE = (
    'Could not check whether the profile is signed in: LinkedIn did not load. Try again later'
)

# Seconds a navigation may take to get a response
NAVIGATION_TIMEOUT = 60


async def wait_for_session(page: Page, timeout: int = LOGIN_TIMEOUT) -> str | None:
    """
    Poll until the browser holds a session past the sign in pages

    The application shell is not a usable signal on its own: LinkedIn interposes consent
    interstitials after a fresh sign in, and those pages carry an established session while
    rendering none of the shell. Leaving the sign in flow behind is what marks success.

    :param page: Page
    :param timeout: int
    :return: str the session cookie, or None on timeout or once the window is closed
    """

    deadline = Deadline(timeout)

    while not deadline.is_past():
        # The person closing the window, or the browser exiting
        if page.is_closed():
            return None

        li_at = await get_session_cookie(page)

        if li_at and not await _is_sign_in_page(page):
            return li_at

        await asyncio.sleep(POLL_INTERVAL)

    return None


async def _is_sign_in_page(page: Page) -> bool:
    """
    Return True while the browser is still on a page that asks who you are
    :param page: Page
    :return: bool
    """

    if is_sign_in_path(page.url):
        return True

    try:
        return bool(
            await run_script(
                page, '(selector) => !!document.querySelector(selector)', Selectors.signInForm
            )
        )
    except BROWSER_ERRORS:
        return True


async def _read_optional_cookie(page: Page, name: str) -> str | None:
    """
    A cookie the session can do without, so an unreadable answer does not cost the session
    :param page: Page
    :param name: str
    :return: str | None
    """

    try:
        return await read_cookie(page, name)
    except BROWSER_ERRORS as e:
        warn(f'Failed to read the {name} cookie', type(e).__name__)
        return None


async def sign_in_async(
    chrome_user_data_dir: str | Path | None = None,
    chrome_path: str | None = None,
    proxy: str | None = None,
) -> dict[str, str | None] | None:
    """
    Open a visible browser and wait for a human to sign in

    Chrome locks a profile directory, so nothing else may have this one open while this runs.
    A missing profile directory is created, owner only, before the browser opens. When the
    call ends without a session - a timeout, a closed browser, an exception or an interrupt -
    the directories it created are removed again, so a failed sign in leaves no empty profile
    behind. A directory that existed before the call is never removed.

    :param chrome_user_data_dir: str | Path | None the profile, the default one when None
    :param chrome_path: str | None the Chrome binary, None for the installed Chrome
    :param proxy: str | None a proxy URL, the one the searches use, so that LinkedIn sees the
        device sign in from the address it is later used from
    :return: dict the credentials the profile ends up holding, or None on timeout or a closed
        browser
    :raises ValueError: for a chrome_path or proxy that cannot be used
    :raises ChromeNotFoundError: when the Chrome to drive is not installed, or not at chrome_path
    """

    return await _sign_in(
        resolve_login_profile(chrome_user_data_dir), BrowserOptions.create(chrome_path, proxy=proxy)
    )


async def _sign_in(profile: Path, options: BrowserOptions) -> dict[str, str | None] | None:
    """
    Open a visible browser on the profile and wait for a human to sign in; see sign_in_async
    :param profile: Path
    :param options: BrowserOptions
    :return: dict | None
    """

    created_dirs = create_profile_dir(profile)
    credentials: dict[str, str | None] | None = None

    try:
        # Chrome writes into the profile until it exits, so the block closes it before any
        # removal below
        async with open_browser(
            headless=False,
            chrome_user_data_dir=str(profile),
            timeout=NAVIGATION_TIMEOUT,
            options=options,
        ) as page:
            # An existing profile may still be signed in, in which case the home page is
            # enough and the sign in page would only redirect back to it
            await navigate(page, HOME_URL)
            await asyncio.sleep(SETTLE_DELAY)

            if not await get_session_cookie(page):
                await navigate(page, LOGIN_URL)

            li_at = await wait_for_session(page)

            if li_at:
                credentials = {
                    'li_at': li_at,
                    'li_rm': await _read_optional_cookie(page, REMEMBER_COOKIE_NAME),
                    'bcookie': await _read_optional_cookie(page, BROWSER_ID_COOKIE_NAME),
                }

        return credentials
    finally:
        if credentials is None:
            # A whole Chrome profile takes a while to delete, so it is done off the event loop
            await asyncio.to_thread(remove_created_profile_dirs, created_dirs)


def sign_in(
    chrome_user_data_dir: str | Path | None = None,
    chrome_path: str | None = None,
    proxy: str | None = None,
) -> dict[str, str | None] | None:
    """
    Open a visible browser and wait for a human to sign in, blocking until it is over; see
    sign_in_async
    :param chrome_user_data_dir: str | Path | None the profile, the default one when None
    :param chrome_path: str | None the Chrome binary, None for the installed Chrome
    :param proxy: str | None a proxy URL
    :return: dict the credentials the profile ends up holding, or None on timeout or a closed
        browser
    :raises RuntimeError: when called inside a running event loop
    """

    require_no_running_loop('sign_in', 'sign_in_async')
    return asyncio.run(sign_in_async(chrome_user_data_dir, chrome_path, proxy))


async def has_credentials(
    chrome_user_data_dir: str | Path | None = None, options: BrowserOptions | None = None
) -> bool:
    """
    Return True if the profile can authenticate without a human

    Either it holds a session, or it holds the remember me cookie LinkedIn issues a new
    session for. Costs one short lived headless browser, which is a better price than
    opening a window somebody then has to close. A profile directory that does not exist
    holds nothing, and is answered without a browser, which would create it. A profile is
    judged signed out only once LinkedIn has loaded without either cookie: a page that never
    gets there says nothing about the profile, and raises rather than reads as signed out.

    :param chrome_user_data_dir: str | Path | None the profile, the default one when None
    :param options: BrowserOptions | None the Chrome binary, extra flags and proxy
    :return: bool
    :raises RuntimeError: when LinkedIn did not load or the browser could not be asked
    """

    profile = resolve_login_profile(chrome_user_data_dir)

    if not profile.is_dir():
        return False

    async with open_browser(
        headless=True,
        chrome_user_data_dir=str(profile),
        timeout=NAVIGATION_TIMEOUT,
        options=options,
    ) as page:
        try:
            await navigate(page, HOME_URL)
            # A throttled or unreachable home page shows Chrome's error page, which is sent
            # no cookie whatever the profile holds
            if not await wait_for_linkedin(page):
                raise RuntimeError(CHECK_FAILED_MESSAGE)
            return bool(
                await read_cookie(page, SESSION_COOKIE_NAME)
                or await read_cookie(page, REMEMBER_COOKIE_NAME)
            )
        except BROWSER_ERRORS as e:
            raise RuntimeError(CHECK_FAILED_MESSAGE) from e


async def ensure_session(
    chrome_user_data_dir: str | Path | None = None, options: BrowserOptions | None = None
) -> bool:
    """
    Sign in interactively, unless the profile can already authenticate on its own

    :param chrome_user_data_dir: str | Path | None the profile, the default one when None
    :param options: BrowserOptions | None the Chrome binary, extra flags and proxy
    :return: bool
    :raises RuntimeError: when the profile could not be checked, before any window opens
    """

    profile = resolve_login_profile(chrome_user_data_dir)
    options = options or BrowserOptions()

    if await has_credentials(profile, options):
        info('The browser profile already carries a session')
        return True

    info(
        f'No session in {profile}: opening a browser to sign in. '
        f'Tick "Keep me logged in" so the profile stays usable.'
    )

    if not await _sign_in(profile, options):
        return False

    info('Signed in, the profile now carries a session')
    return True


def print_credentials(
    chrome_user_data_dir: str | Path,
    credentials: Mapping[str, str | None],
    colorizer: Colorizer | None = None,
) -> None:
    """
    Print copy-paste ready commands for reusing the session a fresh sign in produced

    The commands name the profile with --chrome-profile, except for the default profile,
    which the scraper falls back on by itself when no cookie is in the environment.

    :param chrome_user_data_dir: str | Path the profile that now carries the session
    :param credentials: Mapping the mapping sign_in returns
    :param colorizer: Colorizer | None applies ANSI styling when present, plain text otherwise
    :return: None
    """

    def plain(text: str) -> str:
        return text

    green = colorizer.green if colorizer is not None else plain
    yellow = colorizer.yellow if colorizer is not None else plain
    dim = colorizer.dim if colorizer is not None else plain
    cyan = colorizer.cyan if colorizer is not None else plain
    orange = colorizer.orange if colorizer is not None else plain

    is_default_profile = Path(chrome_user_data_dir).expanduser() == default_chrome_profile()
    profile_flag = (
        '' if is_default_profile else f' --chrome-profile {shlex.quote(str(chrome_user_data_dir))}'
    )

    print()
    print(green('✅ Signed in. The profile now carries the session.'))

    print()
    print(dim('# Search jobs'))
    print(
        f'{cyan("lijs")} {orange("jobs")} "Software Engineer" --location "London" --limit 5'
        f'{profile_flag}'
    )

    print()
    print(dim('# Look up a single job'))
    print(f'{cyan("lijs")} {orange("job")} 123456789{profile_flag}')

    if credentials['li_rm'] and credentials['bcookie']:
        # The remember me pair is the remote-friendly path: LinkedIn issues a fresh session for
        # it, so a host with no display never has to be handed a session cookie that will be
        # retired. The values are single-quoted because bcookie carries double quotes and an
        # ampersand, which an unquoted shell would read as syntax; the exports stay uncoloured
        # so they copy cleanly.
        print()
        print(dim('# Instead of the profile, you can export these environment variables:'))
        print(f"{cyan('LI_RM_COOKIE')}{orange('=')}'{credentials['li_rm']}'")
        print(f"{cyan('LI_BCOOKIE')}{orange('=')}'{credentials['bcookie']}'")
    else:
        print()
        print(
            yellow(
                'No remember me cookie was issued, so this session cannot renew itself: '
                'sign in again with "Keep me logged in" ticked.'
            )
        )
