"""A search of LinkedIn's posts, on a Chrome that only reaches the fake LinkedIn."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import EventBegin, EventPostData, Events
from linkedin_jobs_scraper.exceptions import PageStructureError
from linkedin_jobs_scraper.query import PostQuery

from . import pages
from .conftest import Launch
from .events import record_events
from .fake_linkedin import FakeLinkedin

LINKEDIN = 'https://www.linkedin.com'
RESULTS = (
    '/search/results/content/?keywords=engineer&contentType=%5B%22jobs%22%5D'
    '&sortBy=%5B%22date_posted%22%5D&origin=FACETED_SEARCH'
)

PERSON = EventPostData(
    query='engineer',
    link=f'{LINKEDIN}/feed/update/urn:li:activity:{pages.POST_ID}/',
    urn=f'urn:li:activity:{pages.POST_ID}',
    author_name='Ada Example',
    author_headline='Head of Engineering',
    author_link=f'{LINKEDIN}/in/ada-example/',
    author_connection_degree='3rd+',
    date='2026-11-20',
    posted_at='2026-11-20T09:30:15+00:00',
    date_text='3d • Edited',
    text='We are hiring.\n\nWrite to us or see https://acme.example/jobs at Acme',
    job_links=[f'{LINKEDIN}/jobs/view/4438239210'],
    external_links=['https://acme.example/jobs'],
    company_links=[f'{LINKEDIN}/company/acme/'],
    reactions_count=8,
    comments_count=0,
    reposts_count=1204,
)
RESHARE = EventPostData(
    query='engineer',
    link=f'{LINKEDIN}/feed/update/urn:li:ugcPost:{pages.RESHARING_ID}/',
    urn=f'urn:li:ugcPost:{pages.RESHARING_ID}',
    author_name='Globex',
    author_link=f'{LINKEDIN}/company/globex/',
    date='2026-11-16',
    posted_at='2026-11-16T07:00:00+00:00',
    date_text='1w',
    text='Join my team',
    reshared_author_name='Bob Sample',
    reshared_author_headline='Technical Leader',
    reshared_author_link=f'{LINKEDIN}/in/bob-sample/',
    reshared_text='Open role:\nhttps://careers.example/7',
    reshared_link=f'{LINKEDIN}/feed/update/urn:li:share:{pages.RESHARED_ID}/',
    reshared_posted_at='2026-11-09T18:05:00+00:00',
    job_links=[f'{LINKEDIN}/jobs/view/4492629290'],
    external_links=['https://careers.example/7'],
    company_links=[],
    reactions_count=0,
    comments_count=1,
    reposts_count=0,
)
UNDATED = EventPostData(
    query='engineer',
    author_name='Acme Jobs',
    author_link=f'{LINKEDIN}/showcase/acme-jobs/',
    date='2026-11-23',
    date_text='2h',
    text='Now hiring',
    job_links=[],
    external_links=[],
    company_links=[],
    reactions_count=3,
    comments_count=2,
    reposts_count=1,
)


def _metrics(processed: int, failed: int = 0) -> dict[str, object]:
    return {
        'processed': processed,
        'failed': failed,
        'missed': 0,
        'skipped': 0,
        'throttled': 0,
        'pace': 0.2,
    }


ALL_EVENTS = [
    (Events.BEGIN, EventBegin()),
    (Events.POST_DATA, PERSON),
    (Events.POST_DATA, RESHARE),
    (Events.POST_DATA, UNDATED),
    (Events.METRICS, _metrics(3)),
    (Events.END, None),
]


def test_a_search_of_posts_delivers_those_of_its_first_page(linkedin: FakeLinkedin) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_posts(PostQuery('engineer'))

    assert events == ALL_EVENTS
    assert linkedin.requested == ['/', RESULTS]


def test_posts_are_searched_inside_an_event_loop_one_browser_a_query(
    linkedin: FakeLinkedin, launches: list[Launch]
) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    asyncio.run(scraper.scrape_posts_async([PostQuery('engineer'), PostQuery('engineer')]))

    assert events == ALL_EVENTS * 2
    assert linkedin.requested == ['/', RESULTS] * 2
    # The short launch that reads the User-Agent asks for no argument of a scraping browser
    scraping = [launch for launch in launches if len(launch.requested_arguments) > 1]
    assert len(scraping) == 2


@pytest.mark.parametrize(
    'limit, delivered', [(1, [PERSON]), (2, [PERSON, RESHARE]), (0, [PERSON, RESHARE, UNDATED])]
)
def test_a_search_of_posts_stops_at_its_limit(limit: int, delivered: list[EventPostData]) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_posts(PostQuery('engineer', limit=limit))

    assert [value for event, value in events if event == Events.POST_DATA] == delivered
    assert events[-2:] == [(Events.METRICS, _metrics(len(delivered))), (Events.END, None)]


def test_a_search_that_matches_no_post_begins_and_ends(linkedin: FakeLinkedin) -> None:
    linkedin.posts = pages.NO_POSTS
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_posts(PostQuery('engineer'))

    assert events == [(Events.BEGIN, EventBegin()), (Events.END, None)]


def test_cards_that_dropped_their_key_end_the_run(linkedin: FakeLinkedin) -> None:
    linkedin.posts = pages.posts(
        *(card.replace('update-card-focus', 'card-') for card in pages.POST_CARDS)
    )
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    with pytest.raises(PageStructureError, match='none carries its key'):
        scraper.scrape_posts(PostQuery('engineer'))

    assert events == [(Events.BEGIN, EventBegin())]


def test_five_cards_in_a_row_that_cannot_be_read_end_the_run(linkedin: FakeLinkedin) -> None:
    unreadable = [pages.unreadable_post(f'k{index}') for index in range(5)]
    linkedin.posts = pages.posts(*unreadable, pages.PERSON_POST)
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    with pytest.raises(PageStructureError, match='5 posts in a row failed'):
        scraper.scrape_posts(PostQuery('engineer'))

    assert events == [(Events.BEGIN, EventBegin())]


def test_cards_that_cannot_be_read_among_others_are_counted(linkedin: FakeLinkedin) -> None:
    unreadable = [pages.unreadable_post(f'k{index}') for index in range(8)]
    linkedin.posts = pages.posts(*unreadable[:4], pages.PERSON_POST, *unreadable[4:])
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_posts(PostQuery('engineer'))

    assert events == [
        (Events.BEGIN, EventBegin()),
        (Events.POST_DATA, PERSON),
        (Events.METRICS, _metrics(1, failed=8)),
        (Events.END, None),
    ]
