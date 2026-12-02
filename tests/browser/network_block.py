from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from patchright.async_api import Error, Page, ProxySettings

from linkedin_jobs_scraper.utils.browser import open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.page_script import Deadline, run_script

from .fake_linkedin import FakeLinkedin
from .fake_proxy import PROXY_HOST
from .pages import HOME_TEXT

# Another site the fake answers for, to frame LinkedIn from
THIRD_PARTY_HOST = 'third-party.test'


def block_arguments(port: int, proxy: ProxySettings | None = None) -> tuple[str, ...]:
    """LinkedIn, and a site that frames it, are the local server on that port, whose self-signed certificate is accepted as
    any certificate is. Every other host is unknown, and no proxy is asked for it instead.

    A browser given a proxy resolves no host but the proxy's, which must be the fake proxy: it
    is the one host that resolves, to this machine, and it tunnels every request to LinkedIn."""
    if proxy is None:
        return (
            f'--host-resolver-rules=MAP www.linkedin.com:443 127.0.0.1:{port},'
            f'MAP {THIRD_PARTY_HOST}:443 127.0.0.1:{port},MAP * ^NOTFOUND',
            '--no-proxy-server',
            '--ignore-certificate-errors',
        )
    host = urlsplit(proxy['server']).hostname
    if host != PROXY_HOST:
        raise AssertionError(f'a browser was given a proxy other than the fake one: {host}')
    return (
        f'--host-resolver-rules=MAP {PROXY_HOST} 127.0.0.1,MAP * ^NOTFOUND',
        '--ignore-certificate-errors',
    )


async def _is_unresolved(page: Page, url: str) -> bool:
    try:
        await page.goto(url, wait_until='commit')
    except Error as e:
        return 'net::ERR_NAME_NOT_RESOLVED' in e.message
    return False


async def _shows(page: Page, url: str, *texts: str) -> bool:
    await page.goto(url, wait_until='commit')
    deadline = Deadline(5)
    while not deadline.is_past():
        try:
            shown = str(await run_script(page, '() => document.body && document.body.innerText'))
        except Error:
            shown = ''
        if all(text in shown for text in texts):
            return True
        await asyncio.sleep(0.05)
    return False


async def _assert_blocked(fake: FakeLinkedin) -> None:
    async with open_browser() as page:
        # A tab per check: a tab that failed to navigate goes on loading Chrome's error page
        for host in ('127.0.0.1', 'localhost'):
            tab = await page.context.new_page()
            is_blocked = await _is_unresolved(tab, f'https://{host}:{fake.port}/')
            assert is_blocked, f'{host} is not blocked'
        assert fake.requests == [], 'a blocked host was asked for a page'
        tab = await page.context.new_page()
        assert await _shows(tab, HOME_URL, HOME_TEXT), 'LinkedIn is not the local server'


def assert_blocked(fake: FakeLinkedin) -> None:
    """Open the server under names that reach it without the block, so that a block that does not
    hold lets nothing off this machine."""
    asyncio.run(_assert_blocked(fake))
