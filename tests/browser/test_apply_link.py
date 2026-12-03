"""A server-action apply button: its site is read from the answer to the request it makes, and the
modal it opens is dismissed, never confirmed."""

from __future__ import annotations

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import EventData, Events
from linkedin_jobs_scraper.query import Query, QueryOptions

from .events import record_events
from .fake_linkedin import FakeLinkedin
from .pages import NAVIGATION_PATH, SERVER_ACTION_JOBS, SERVER_ACTION_QUERY, apply_site

NAVIGATION_REQUEST = (
    f'{NAVIGATION_PATH}?screenId=com.linkedin.sdui.flagshipnav.jobs.ShareYourProfileModal'
)


def _delivered(events: list[tuple[Events, object]]) -> list[tuple[str, str]]:
    assert [event for event, _value in events if event == Events.ERROR] == []
    return [
        (value.job_id, value.apply_link)
        for event, value in events
        if event == Events.DATA and isinstance(value, EventData)
    ]


def test_a_single_job_delivers_the_site_of_its_server_action_button(
    linkedin: FakeLinkedin,
) -> None:
    job_id = SERVER_ACTION_JOBS[0]
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_job(job_id, apply_link=True)

    assert _delivered(events) == [(job_id, apply_site(job_id))]
    assert linkedin.requested == ['/', f'/jobs/view/{job_id}/', NAVIGATION_REQUEST]


def test_a_search_delivers_the_site_of_each_server_action_button(linkedin: FakeLinkedin) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    options = QueryOptions(locations=['103350119'], limit=2, apply_link=True)
    scraper.run(Query(query=SERVER_ACTION_QUERY, options=options))

    # The second button is clicked only once the modal of the first has gone
    assert _delivered(events) == [(job_id, apply_site(job_id)) for job_id in SERVER_ACTION_JOBS]
    assert linkedin.requested == [
        '/',
        '/jobs/search-results/?keywords=server+action&geoId=103350119&start=0',
        f'/fake/details/{SERVER_ACTION_JOBS[0]}',
        NAVIGATION_REQUEST,
        f'/fake/details/{SERVER_ACTION_JOBS[1]}',
        NAVIGATION_REQUEST,
    ]
