"""`_is_session_lost` on Chrome, whose cookies belong to the whole browser rather than to the
document on screen: each page the scraper can be left on, with the session in each state."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from patchright.async_api import Error, Page

from linkedin_jobs_scraper.strategies.authenticated_strategy import AuthenticatedStrategy
from linkedin_jobs_scraper.utils.browser import navigate, open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.session import (
    SESSION_COOKIE_NAME,
    delete_session_cookie,
    set_session_cookie,
)

from .fake_linkedin import SESSION, SIGN_OUT_PATH, SLOW_DELAY, SLOW_PATH, THROTTLED_PATH
from .network_block import THIRD_PARTY_HOST

LINKEDIN = HOME_URL.rstrip('/')
THIRD_PARTY_URL = f'https://{THIRD_PARTY_HOST}/'


async def browser_holds_session(page: Page) -> bool:
    return any(cookie['name'] == SESSION_COOKIE_NAME for cookie in await page.context.cookies())


def judge(session: str | None, scenario: Callable[[Page], Awaitable[None]]) -> bool:
    """Open a browser holding session, or none, play scenario, then ask whether it is lost"""

    async def run() -> bool:
        async with open_browser() as page:
            if session is not None:
                assert await set_session_cookie(page, session)
            await scenario(page)
            return await AuthenticatedStrategy._is_session_lost(page)

    return asyncio.run(run())


async def signed_in_home(page: Page) -> None:
    await navigate(page, HOME_URL)


def test_a_signed_in_page_has_not_lost_the_session() -> None:
    assert judge(SESSION, signed_in_home) is False


def test_a_guest_page_with_the_cookie_still_in_the_jar_has_not_lost_it() -> None:
    # LinkedIn renders the guest page and leaves the refused cookie where it is: the page,
    # judged by _is_guest_page, tells it apart, not the jar
    async def guest(page: Page) -> None:
        await navigate(page, f'{LINKEDIN}/jobs/view/1/')
        assert await browser_holds_session(page)

    assert judge('refused-session', guest) is False


def test_a_linkedin_page_without_the_cookie_has_lost_the_session() -> None:
    async def removed(page: Page) -> None:
        await navigate(page, HOME_URL)
        await delete_session_cookie(page)

    assert judge(SESSION, removed) is True


def test_a_cookie_linkedin_expires_is_a_lost_session() -> None:
    async def expired(page: Page) -> None:
        await navigate(page, f'{LINKEDIN}{SIGN_OUT_PATH}')
        assert not await browser_holds_session(page)

    assert judge(SESSION, expired) is True


@pytest.mark.parametrize('session', [SESSION, None])
def test_a_throttled_page_says_nothing_about_the_session(session: str | None) -> None:
    async def throttled(page: Page) -> None:
        await navigate(page, f'{LINKEDIN}{THROTTLED_PATH}')

    assert judge(session, throttled) is False


@pytest.mark.parametrize('session', [SESSION, None])
def test_chrome_error_page_says_nothing_about_the_session(session: str | None) -> None:
    async def unreachable(page: Page) -> None:
        await navigate(page, HOME_URL)
        with pytest.raises(Error, match='ERR_NAME_NOT_RESOLVED'):
            await page.goto('https://unreachable.test/', wait_until='commit')

    assert judge(session, unreachable) is False


@pytest.mark.parametrize('session', [SESSION, None])
def test_a_page_off_linkedin_says_nothing_about_the_session(session: str | None) -> None:
    async def off_linkedin(page: Page) -> None:
        await navigate(page, THIRD_PARTY_URL)
        # The browser holds the session even where the document on screen is sent none
        assert await browser_holds_session(page) is (session is not None)

    assert judge(session, off_linkedin) is False


def test_a_tab_that_has_loaded_nothing_says_nothing_about_the_session() -> None:
    async def blank(page: Page) -> None:
        assert page.url == 'about:blank'

    assert judge(None, blank) is False


@pytest.mark.parametrize('origin', [HOME_URL, THIRD_PARTY_URL])
@pytest.mark.parametrize('keeps_session', [True, False])
def test_a_navigation_on_its_way_never_reads_as_a_lost_session(
    origin: str, keeps_session: bool
) -> None:
    """While a navigation is held, the answer is True only on a LinkedIn page without the
    session, the old one or the new; Chrome's timing decides which page is read. Once the new
    page is on screen, its jar decides."""

    async def run() -> tuple[bool, bool]:
        async with open_browser() as page:
            assert await set_session_cookie(page, SESSION)
            await navigate(page, origin)
            navigation = asyncio.ensure_future(navigate(page, f'{LINKEDIN}{SLOW_PATH}'))
            await asyncio.sleep(SLOW_DELAY / 3)
            assert page.url.rstrip('/') == origin.rstrip('/')
            if not keeps_session:
                await delete_session_cookie(page)
            during = await AuthenticatedStrategy._is_session_lost(page)
            await navigation
            return during, await AuthenticatedStrategy._is_session_lost(page)

    during, after = asyncio.run(run())

    if keeps_session or origin == THIRD_PARTY_URL:
        assert during is False
    assert after is not keeps_session
