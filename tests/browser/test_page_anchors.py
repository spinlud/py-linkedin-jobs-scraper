"""The anchors that tell a signed in page from a logged out one, on the pages as captured live."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper.login import _is_sign_in_page
from linkedin_jobs_scraper.strategies.authenticated_strategy import (
    AuthenticatedStrategy,
    Selectors,
)
from linkedin_jobs_scraper.utils.browser import navigate, open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.page_script import run_script

from . import pages
from .fake_linkedin import BARE_PATH, BARE_SIGN_IN_PATH, SIGN_IN_PATH, FakeLinkedin

LOGGED_OUT = {
    'guest home': pages.GUEST_HOME,
    'sign in': pages.SIGN_IN,
    'guest jobs': pages.SIGNED_OUT,
}
SIGNED_IN = {
    'home': pages.HOME,
    'search': ''.join(pages.SEARCH),
    'single job': pages.single_job('4438239210'),
}

# Links in a job's description that name a sign in page on other sites, directly and through
# LinkedIn's redirect
EXTERNAL_SIGN_IN_LINKS = (
    '<a href="https://jobs.example.com/login">Apply</a>'
    '<a href="https://careers.example.com/signup?ref=linkedin">Join</a>'
    '<a href="https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample.com%2Flogin">Go</a>'
)


def _signed_in_without(html: str, *anchors: str) -> str:
    for anchor in anchors:
        html = html.replace(anchor, '')
    return html


def _matches(html: str, selector: str) -> bool:
    async def run() -> bool:
        async with open_browser() as page:
            await page.set_content(html)
            return bool(
                await run_script(page, '(selector) => !!document.querySelector(selector)', selector)
            )

    return asyncio.run(run())


def _is_guest(html: str) -> bool:
    async def run() -> bool:
        async with open_browser() as page:
            await page.set_content(html)
            return await AuthenticatedStrategy._is_guest_page(page)

    return asyncio.run(run())


@pytest.mark.parametrize('html', LOGGED_OUT.values(), ids=LOGGED_OUT.keys())
def test_a_logged_out_page_is_a_guest_page(html: str) -> None:
    assert _matches(html, Selectors.guestMarkers)
    assert not _matches(html, Selectors.appShell)
    assert _is_guest(html)


@pytest.mark.parametrize('html', [pages.SIGN_IN, pages.SIGNED_OUT], ids=['sign in', 'guest jobs'])
def test_a_page_asking_who_you_are_is_a_sign_in_page(html: str) -> None:
    async def run() -> bool:
        async with open_browser() as page:
            await page.set_content(html)
            return await _is_sign_in_page(page)

    assert asyncio.run(run())


@pytest.mark.parametrize('html', SIGNED_IN.values(), ids=SIGNED_IN.keys())
def test_a_signed_in_page_is_neither_guest_nor_sign_in(html: str) -> None:
    assert _matches(html, Selectors.appShell)
    assert not _matches(html, Selectors.signInForm)
    assert not _is_guest(html)


@pytest.mark.parametrize(
    'html',
    [
        # Without the navigation's test id
        _signed_in_without(pages.HOME, 'data-testid="primary-nav"'),
        # Nor its component key: the links only a member has
        _signed_in_without(
            pages.HOME,
            'data-testid="primary-nav"',
            'componentkey="primaryNavLinksComponentRef"',
        ),
        # The same links on LinkedIn's origin
        _signed_in_without(
            pages.HOME,
            'data-testid="primary-nav"',
            'componentkey="primaryNavLinksComponentRef"',
        ).replace('href="/', 'href="https://www.linkedin.com/'),
    ],
    ids=['component key', 'relative links', 'absolute links'],
)
def test_the_signed_in_navigation_is_recognised_by_any_of_its_anchors(html: str) -> None:
    assert _matches(html, Selectors.appShell)


def test_links_to_sign_in_pages_of_other_sites_are_no_guest_marker() -> None:
    job = pages.job_details('4438239210').replace(
        '<div data-testid="expandable-text-box">',
        f'<div data-testid="expandable-text-box">{EXTERNAL_SIGN_IN_LINKS}',
    )
    # Even with no navigation recognised, only LinkedIn's own sign in links count
    html = f'{pages.HEAD}<main>{job}</main>'

    assert not _matches(html, Selectors.guestMarkers)
    assert not _is_guest(html)


@pytest.mark.parametrize(
    'path, is_guest',
    [
        (SIGN_IN_PATH, True),
        # A sign in path whose page shows no marker yet
        (BARE_SIGN_IN_PATH, True),
        # A sign in path only named in the query string
        (f'{BARE_PATH}?session_redirect=%2Flogin', False),
    ],
)
def test_a_sign_in_path_without_the_navigation_is_a_guest_page(
    linkedin: FakeLinkedin, path: str, is_guest: bool
) -> None:
    async def run() -> bool:
        async with open_browser() as page:
            await navigate(page, f'{HOME_URL}{path}')
            await page.wait_for_load_state()
            return await AuthenticatedStrategy._is_guest_page(page)

    assert asyncio.run(run()) is is_guest
