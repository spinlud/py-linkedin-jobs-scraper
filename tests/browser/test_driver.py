from __future__ import annotations

import asyncio

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.utils.browser import open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.page_script import run_script
from linkedin_jobs_scraper.utils.session import wait_for_linkedin

from .conftest import Launch
from .fake_linkedin import FakeLinkedin


def test_the_scraper_drives_a_browser_started_with_the_package_options(
    linkedin: FakeLinkedin, launches: list[Launch]
) -> None:
    LinkedinScraper(slow_mo=0.2).scrape_job('1')

    _user_agent_reader, browser = launches
    # The labels the selectors anchor on are matched in English
    assert '--lang=en-GB' in browser.requested_arguments
    user_agents = {request.headers['User-Agent'] for request in linkedin.requests}
    assert len(user_agents) == 1
    user_agent = user_agents.pop()
    assert 'Headless' not in user_agent
    # Set at launch, not only on the page that is open
    assert f'--user-agent={user_agent}' in browser.requested_arguments


def test_a_page_sees_no_automation() -> None:
    async def read() -> tuple[object, object]:
        async with open_browser() as page:
            await page.goto(HOME_URL, wait_until='commit')
            assert await wait_for_linkedin(page)
            return (
                await run_script(page, '() => navigator.webdriver'),
                await run_script(page, '() => navigator.userAgent'),
            )

    webdriver, user_agent = asyncio.run(read())

    assert webdriver is False
    assert 'Headless' not in str(user_agent)
