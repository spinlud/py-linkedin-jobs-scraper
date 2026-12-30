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
COMPANY_TEXTS = [text.strip() for text in pages.JOBS[SHOWN]['company_texts']]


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


def _read_details_in(html: str, job_id: str) -> RawJobDetails | None:
    async def run() -> RawJobDetails | None:
        async with open_browser() as page:
            await page.set_content(html)
            return await AuthenticatedStrategy._read_job_details(page, job_id, timeout=2)

    return asyncio.run(run())


def test_the_details_are_read_whatever_the_accounts_language(linkedin: FakeLinkedin) -> None:
    details = _read_details_in(
        pages.job_details(SHOWN).replace('About the job', 'Descrizione del lavoro'), SHOWN
    )

    assert details is not None
    assert 'Lexroom is building the AI platform' in details['description_text']


def test_the_company_is_read_from_its_section_whatever_its_key() -> None:
    html = pages.job_details(SHOWN)
    key = pages.COMPANY_KEY.format(SHOWN)
    assert key in html

    details = _read_details_in(html.replace(key, '526f5016-752c-4d39-bf88-90ad609d1f0a'), SHOWN)

    assert details is not None
    assert details['company_texts'] == COMPANY_TEXTS
    assert details['company_description_text'] == f'{pages.COMPANY_BIO}… more'


def test_the_company_is_read_from_the_section_keyed_by_the_job() -> None:
    # A link to another company comes first, in a section of its own
    link = '<a href="https://www.linkedin.com/company/other-co/"><p>Other Co</p></a>'
    other = f'<div><h2>Similar companies</h2>{link}</div>'
    section = f'<div componentkey="{pages.COMPANY_KEY.format(SHOWN)}">'
    html = pages.job_details(SHOWN)
    assert section in html

    details = _read_details_in(html.replace(section, other + section), SHOWN)

    assert details is not None
    assert details['company_texts'] == COMPANY_TEXTS


def test_the_company_texts_leave_its_description_out() -> None:
    details = _read_details_in(pages.job_details(SHOWN), SHOWN)

    assert details is not None
    assert details['company_texts'] == COMPANY_TEXTS
    assert details['company_description_text'] == f'{pages.COMPANY_BIO}… more'


def test_a_short_company_description_has_no_toggle_to_leave_out() -> None:
    bio = f'{pages.COMPANY_BIO}{pages.EXPAND_TOGGLE}'
    html = pages.job_details(SHOWN)
    assert bio in html

    details = _read_details_in(html.replace(bio, pages.COMPANY_BIO), SHOWN)

    assert details is not None
    assert details['company_texts'] == COMPANY_TEXTS
    assert details['company_description_text'] == pages.COMPANY_BIO


def test_the_texts_of_the_posting_section_leave_the_posting_out() -> None:
    details = _read_details_in(pages.job_details(SHOWN), SHOWN)

    assert details is not None
    assert details['about_texts'] == [
        'About the job',
        'Benefits found in job post',
        'Commuter benefits, Disability insurance, 401(k)',
    ]


def test_the_image_labels_are_those_above_the_posting() -> None:
    details = _read_details_in(pages.job_details(OTHER, pages.MORE_JOBS.format(OTHER)), OTHER)

    assert details is not None
    assert details['image_labels'] == ['Company logo for, Lexroom.']
    assert details['company_texts'] == COMPANY_TEXTS


def test_a_posting_linking_to_a_company_is_still_the_job_description() -> None:
    link = '<a href="https://www.linkedin.com/company/partner-co/">Partner Co</a>'
    html = pages.job_details(SHOWN).replace('<p class="x">', f'<p class="x">We work with {link}. ')

    details = _read_details_in(html, SHOWN)

    assert details is not None
    assert 'We work with Partner Co.' in details['description_text']
    assert pages.COMPANY_BIO not in details['description_text']
    assert '201-500 employees' in details['company_texts']


def test_a_company_bio_alone_is_not_taken_for_the_job_description() -> None:
    # The company's section has arrived, the posting has not
    html = pages.job_details(SHOWN).replace(
        'Lexroom is building the AI platform where legal work gets done.', ''
    )
    html = html.replace('<div data-testid="expandable-text-box"><div>', '<div><div>', 1)

    assert _read_details_in(html, SHOWN) is None
