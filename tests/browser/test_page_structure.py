"""A search on a LinkedIn page whose structure changed ends in PageStructureError."""

from __future__ import annotations

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import Events
from linkedin_jobs_scraper.exceptions import PageStructureError
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies.authenticated_strategy import (
    MAX_CONSECUTIVE_JOB_FAILURES,
    AuthenticatedStrategy,
)
from linkedin_jobs_scraper.utils.browser import Page
from linkedin_jobs_scraper.utils.job_record import RawJobDetails

from . import pages
from .events import record_events
from .fake_linkedin import FakeLinkedin
from .test_search import BEGIN


def _query() -> Query:
    return Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=10))


def test_cards_that_dropped_their_id_key_fail_the_run(linkedin: FakeLinkedin) -> None:
    linkedin.search = pages.search(key_prefix='job-card-')
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    with pytest.raises(PageStructureError, match='no job id could be read'):
        scraper.run(_query())

    assert events == [(Events.BEGIN, BEGIN)]


def test_cards_that_dropped_their_id_key_and_their_count_still_open_the_page(
    linkedin: FakeLinkedin,
) -> None:
    first, rest = pages.search(key_prefix='job-card-')
    linkedin.search = (first.replace('<p>99+ results</p>', ''), rest)
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    with pytest.raises(PageStructureError, match='no job id could be read'):
        scraper.run(_query())

    assert events == [(Events.BEGIN, BEGIN._replace(total=None, total_capped=False))]


def test_details_no_job_can_be_read_from_fail_the_run(
    linkedin: FakeLinkedin, monkeypatch: pytest.MonkeyPatch
) -> None:
    linkedin.details_changed = True
    read_job_details = AuthenticatedStrategy._read_job_details

    # Each job waits a second for its details rather than five, to fit the test's time
    async def read_quickly(page: Page, job_id: str, _timeout: float = 5) -> RawJobDetails | None:
        return await read_job_details(page, job_id, 1)

    monkeypatch.setattr(AuthenticatedStrategy, '_read_job_details', read_quickly)
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    with pytest.raises(PageStructureError, match=f'{MAX_CONSECUTIVE_JOB_FAILURES} jobs in a row'):
        scraper.run(_query())

    assert events == [(Events.BEGIN, BEGIN)]
    # The jobs opened, one after the other; a job whose details are missing is asked again
    opened = {path for path in linkedin.requested if path.startswith(pages.DETAILS_PATH)}
    assert len(opened) == MAX_CONSECUTIVE_JOB_FAILURES
