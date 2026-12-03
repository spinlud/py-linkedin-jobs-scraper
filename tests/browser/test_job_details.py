"""`_read_job_details` on Chrome: the "About the job" section belongs to the job whose details
are on screen, not to whichever job the panel was asked for."""

from __future__ import annotations

import asyncio

from linkedin_jobs_scraper.strategies.authenticated_strategy import AuthenticatedStrategy
from linkedin_jobs_scraper.utils.browser import navigate, open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.job_record import RawJobDetails
from linkedin_jobs_scraper.utils.session import set_session_cookie

from . import pages
from .fake_linkedin import SESSION, FakeLinkedin

SHOWN = '4438239210'
OTHER = '4492629290'


def read_details_on_panel_of(shown: str, job_id: str) -> RawJobDetails | None:
    async def run() -> RawJobDetails | None:
        async with open_browser() as page:
            assert await set_session_cookie(page, SESSION)
            await navigate(page, f'{HOME_URL.rstrip("/")}{pages.DETAILS_PATH}{shown}')
            return await AuthenticatedStrategy._read_job_details(page, job_id, timeout=2)

    return asyncio.run(run())


def test_the_details_of_the_job_on_screen_are_read(linkedin: FakeLinkedin) -> None:
    details = read_details_on_panel_of(SHOWN, SHOWN)

    assert details is not None
    assert details['job_id'] == SHOWN
    assert 'Lexroom is building the AI platform' in details['description_text']


def test_the_details_of_another_job_are_not_read_as_this_ones(linkedin: FakeLinkedin) -> None:
    # The panel still shows the previous job while the clicked one loads
    assert read_details_on_panel_of(SHOWN, OTHER) is None


def test_the_details_are_read_whatever_the_accounts_language(linkedin: FakeLinkedin) -> None:
    async def run() -> RawJobDetails | None:
        async with open_browser() as page:
            await page.set_content(
                pages.job_details(SHOWN).replace('About the job', 'Descrizione del lavoro')
            )
            return await AuthenticatedStrategy._read_job_details(page, SHOWN, timeout=2)

    details = asyncio.run(run())

    assert details is not None
    assert 'Lexroom is building the AI platform' in details['description_text']


def _read_details_in(html: str, job_id: str) -> RawJobDetails | None:
    async def run() -> RawJobDetails | None:
        async with open_browser() as page:
            await page.set_content(html)
            return await AuthenticatedStrategy._read_job_details(page, job_id, timeout=2)

    return asyncio.run(run())


def test_the_company_is_read_from_its_section_whatever_its_key(linkedin: FakeLinkedin) -> None:
    details = read_details_on_panel_of(SHOWN, SHOWN)

    assert details is not None
    assert '201-500 employees' in details['company_texts']
    assert 'JobDetails_AboutTheCompany' not in pages.job_details(SHOWN)


def test_a_posting_linking_to_a_company_is_still_the_job_description() -> None:
    link = '<a href="https://www.linkedin.com/company/partner-co/">Partner Co</a>'
    html = pages.job_details(SHOWN, company_bio=True).replace(
        '<p class="x">', f'<p class="x">We work with {link}. '
    )

    details = _read_details_in(html, SHOWN)

    assert details is not None
    assert 'We work with Partner Co.' in details['description_text']
    assert pages.COMPANY_BIO not in details['description_text']
    assert '201-500 employees' in details['company_texts']


def test_a_company_bio_alone_is_not_taken_for_the_job_description() -> None:
    # The company's section has arrived, the posting has not
    html = pages.job_details(SHOWN, company_bio=True).replace(
        'Lexroom is building the AI platform where legal work gets done.', ''
    )
    html = html.replace('<div data-testid="expandable-text-box"><div>', '<div><div>', 1)

    assert _read_details_in(html, SHOWN) is None
