"""`_read_job_details` on Chrome: the "About the job" section belongs to the job whose details
are on screen, not to whichever job the panel was asked for."""

from __future__ import annotations

from collections.abc import Callable

from selenium.webdriver.remote.webdriver import WebDriver

from linkedin_jobs_scraper.strategies.authenticated_strategy import AuthenticatedStrategy
from linkedin_jobs_scraper.utils.chrome_driver import build_driver, quit_driver
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.job_record import RawJobDetails
from linkedin_jobs_scraper.utils.session import set_session_cookie, wait_for_linkedin

from . import pages
from .fake_linkedin import SESSION, FakeLinkedin

SHOWN = '4438239210'
OTHER = '4492629290'


def read_details_on_panel_of(
    shown: str, job_id: str, prepare: Callable[[WebDriver], None] | None = None
) -> RawJobDetails | None:
    driver = build_driver()
    try:
        driver.get(HOME_URL)
        assert wait_for_linkedin(driver)
        assert set_session_cookie(driver, SESSION)
        driver.get(f'{HOME_URL.rstrip("/")}{pages.DETAILS_PATH}{shown}')
        if prepare is not None:
            prepare(driver)
        return AuthenticatedStrategy._read_job_details(driver, job_id, timeout=2)
    finally:
        quit_driver(driver)


def test_the_details_of_the_job_on_screen_are_read(linkedin: FakeLinkedin) -> None:
    details = read_details_on_panel_of(SHOWN, SHOWN)

    assert details is not None
    assert details['job_id'] == SHOWN
    assert 'Lexroom is building the AI platform' in details['description_text']


def test_the_details_of_another_job_are_not_read_as_this_ones(linkedin: FakeLinkedin) -> None:
    # The panel still shows the previous job while the clicked one loads
    assert read_details_on_panel_of(SHOWN, OTHER) is None


def test_the_details_are_read_whatever_the_accounts_language(linkedin: FakeLinkedin) -> None:
    def in_italian(driver: WebDriver) -> None:
        html = pages.job_details(SHOWN).replace('About the job', 'Descrizione del lavoro')
        driver.execute_script('document.body.innerHTML = arguments[0]', html)

    details = read_details_on_panel_of(SHOWN, SHOWN, in_italian)

    assert details is not None
    assert 'Lexroom is building the AI platform' in details['description_text']
