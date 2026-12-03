"""The cookies a LinkedIn session is made of: reading them, and injecting them."""

import asyncio
from time import time
from urllib.parse import urlsplit

from .browser import Page
from .browser_errors import BROWSER_ERRORS
from .logger import warn
from .page_script import SCRIPT_TIMEOUT, Deadline, as_str, run_script

SESSION_COOKIE_NAME = 'li_at'

# LinkedIn sets the cookie on this domain itself, odd as the leading dot on a host name
# looks. Injecting it anywhere else leaves the session unauthenticated.
SESSION_COOKIE_DOMAIN = '.www.linkedin.com'

# The remember me cookie, issued only to a sign in that ticked "Keep me logged in". It
# lasts a year, outliving the session cookie by a long way, and LinkedIn accepts it in
# place of a password when minting a new session.
REMEMBER_COOKIE_NAME = 'li_rm'
REMEMBER_COOKIE_DOMAIN = SESSION_COOKIE_DOMAIN

# The browser id the remember me cookie was issued to. LinkedIn reissues a session for the
# pair and for nothing less: measured on a pristine profile, li_rm on its own is turned
# away at the sign in page, and so is li_rm next to a different browser's id.
BROWSER_ID_COOKIE_NAME = 'bcookie'
BROWSER_ID_COOKIE_DOMAIN = '.linkedin.com'

# Chrome discards a cookie carrying no expiry as soon as the browser closes, which would
# leave a persistent profile holding a session and nothing able to renew it. LinkedIn issues
# the pair with exactly this lifetime, so an injected one is given the same; guessing long is
# harmless either way, since a pair LinkedIn no longer honours is refused and falls back.
REMEMBER_COOKIE_MAX_AGE = 365 * 24 * 60 * 60

# LinkedIn refuses a session in two ways, and only one of them clears the cookie: it either
# sends li_at back with an expiry in the past, or redirects to one of these paths while
# leaving the cookie in the jar. Both have been observed on the same cookie.
SIGN_IN_PATHS = ('/uas/login', '/login', '/checkpoint/lg/login', '/authwall')

# How long to wait for a navigation to put the browser back on LinkedIn. A navigation returns
# as soon as its response starts to arrive, long before its page is on screen.
DOMAIN_WAIT_TIMEOUT = 10

POLL_INTERVAL = 0.1


def is_sign_in_path(url: str) -> bool:
    """
    Return True if url is on LinkedIn and its path is one of SIGN_IN_PATHS, whatever its query
    string says
    :param url: str
    :return: bool
    """

    if not is_linkedin_url(url):
        return False
    path = urlsplit(url).path
    return any(path.startswith(prefix) for prefix in SIGN_IN_PATHS)


def is_linkedin_host(hostname: str | None) -> bool:
    """
    Return True if hostname is linkedin.com or one of its subdomains
    :param hostname: str | None
    :return: bool
    """

    return hostname == 'linkedin.com' or (hostname or '').endswith('.linkedin.com')


def is_linkedin_url(url: str) -> bool:
    """
    Return True if url is served by LinkedIn
    :param url: str
    :return: bool
    """

    return is_linkedin_host(urlsplit(url).hostname)


async def is_on_linkedin(page: Page, timeout: float = SCRIPT_TIMEOUT) -> bool:
    """
    Return True if the browser is showing a document served by LinkedIn

    Everything below reads the cookies the browser sends the url on screen. On an error page -
    a network failure, or the HTTP 429 LinkedIn answers a fast run with - there are none,
    whatever the browser holds. So no conclusion about a session may be drawn without asking
    this first.

    :param page: Page
    :param timeout: float seconds the page has to answer
    :return: bool
    """

    try:
        hostname = await run_script(page, '() => document.location.hostname', timeout=timeout)
    except BROWSER_ERRORS:
        return False

    return is_linkedin_host(as_str(hostname or '', 'hostname'))


async def wait_for_linkedin(page: Page, timeout: float = DOMAIN_WAIT_TIMEOUT) -> bool:
    """
    Poll until the browser is on a LinkedIn document
    :param page: Page
    :param timeout: float
    :return: bool
    """

    deadline = Deadline(timeout)

    while not deadline.is_past():
        if await is_on_linkedin(page, deadline.script_timeout()):
            return True

        await asyncio.sleep(POLL_INTERVAL)

    return False


async def read_cookie(page: Page, name: str) -> str | None:
    """
    Read a cookie the document on screen would be sent, by the url it was served from
    :param page: Page
    :param name: str
    :return: str, or None when the document would be sent none
    :raises BROWSER_ERRORS: when the browser could not be asked
    """

    url = page.url

    # Chrome's own error page, and a tab that has loaded nothing yet, are sent no cookie
    if not url.startswith(('https://', 'http://')):
        return None

    cookies = await page.context.cookies(url)

    return next((cookie['value'] for cookie in cookies if cookie['name'] == name), None)


async def get_cookie(page: Page, name: str) -> str | None:
    """
    Read a cookie the document on screen would be sent, None as well when the browser could
    not be asked
    :param page: Page
    :param name: str
    :return: str
    """

    try:
        return await read_cookie(page, name)
    except BROWSER_ERRORS:
        return None


async def set_cookie(
    page: Page, name: str, value: str, domain: str, max_age: int | None = None
) -> bool:
    """
    Inject a cookie into the browser
    :param page: Page
    :param name: str
    :param value: str
    :param domain: str
    :param max_age: int | None seconds to keep it for, or None to drop it when the browser closes
    :return: bool
    """

    try:
        await page.context.add_cookies(
            [
                {
                    'name': name,
                    'value': value,
                    'domain': domain,
                    'path': '/',
                    # -1 is a cookie the browser drops when it closes
                    'expires': -1 if max_age is None else int(time() + max_age),
                }
            ]
        )
        return True
    except BROWSER_ERRORS as e:
        # The browser's message may quote the cookie it refused, so only its kind is logged
        warn(f'Failed to set the {name} cookie', type(e).__name__)
        return False


async def delete_session_cookie(page: Page) -> None:
    """
    Remove the session cookie from the browser
    :param page: Page
    :return: None
    """

    try:
        await page.context.clear_cookies(name=SESSION_COOKIE_NAME)
    except BROWSER_ERRORS:
        pass


async def get_session_cookie(page: Page) -> str | None:
    """
    Read the session cookie the document on screen would be sent
    :param page: Page
    :return: str
    """

    return await get_cookie(page, SESSION_COOKIE_NAME)


async def set_session_cookie(page: Page, li_at: str) -> bool:
    """
    Inject a session cookie into the browser
    :param page: Page
    :param li_at: str
    :return: bool
    """

    return await set_cookie(page, SESSION_COOKIE_NAME, li_at, SESSION_COOKIE_DOMAIN)


async def set_remember_me_cookies(page: Page, li_rm: str, bcookie: str) -> bool:
    """
    Inject the credential LinkedIn accepts in place of a password

    Both halves are required, and the browser id replaces the one the browser generated
    for itself: the pair only works together. They are injected to last, so that a
    persistent profile keeps them and can renew its own session once the environment that
    supplied them is gone.

    :param page: Page
    :param li_rm: str
    :param bcookie: str
    :return: bool
    """

    return await set_cookie(
        page, REMEMBER_COOKIE_NAME, li_rm, REMEMBER_COOKIE_DOMAIN, REMEMBER_COOKIE_MAX_AGE
    ) and await set_cookie(
        page, BROWSER_ID_COOKIE_NAME, bcookie, BROWSER_ID_COOKIE_DOMAIN, REMEMBER_COOKIE_MAX_AGE
    )
