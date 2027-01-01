"""A search of LinkedIn's posts, on a Chrome that only reaches the fake LinkedIn."""

from __future__ import annotations

import asyncio

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import EventBegin, EventMetrics, EventPostData, Events
from linkedin_jobs_scraper.exceptions import PageStructureError
from linkedin_jobs_scraper.query import PostQuery
from linkedin_jobs_scraper.strategies import authenticated_strategy, posts_strategy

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

    asyncio.run(scraper.scrape_posts_async([PostQuery('engineer', limit=3)] * 2))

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


def _serve(linkedin: FakeLinkedin, *batches: list[int], is_virtualized: bool = False) -> None:
    """Serve the numbered posts of the first batch with the page, and each other on a scroll"""
    first, *rest = [tuple(map(pages.numbered_post, batch)) for batch in batches]
    linkedin.posts = pages.scrollable_posts(*first, is_virtualized=is_virtualized)
    linkedin.post_batches = rest


class Run:
    """A search as its listeners see it: the names of what it emitted, in order, the number of
    each post with the requests for more made before it, and the counts at each METRICS."""

    def __init__(self, linkedin: FakeLinkedin, limit: int = 25) -> None:
        self.events: list[str] = []
        self.posts: list[int] = []
        self.requests_before: list[int] = []
        self.processed: list[int] = []
        self.throttled = 0
        self._linkedin = linkedin

        scraper = LinkedinScraper(slow_mo=0.2)
        scraper.on(Events.BEGIN, lambda _begin: self.events.append('BEGIN'))
        scraper.on(Events.POST_DATA, self._on_post)
        scraper.on(Events.METRICS, self._on_metrics)
        scraper.on(Events.END, lambda: self.events.append('END'))
        scraper.scrape_posts(PostQuery('engineer', limit=limit))

    @property
    def requests(self) -> int:
        """How many times the page has asked for more posts"""
        return self._linkedin.requested.count(pages.PAGINATION_PATH)

    def _on_post(self, post: EventPostData) -> None:
        self.events.append('POST')
        self.posts.append(int(post.text.removeprefix('Post ')))
        self.requests_before.append(self.requests)

    def _on_metrics(self, metrics: EventMetrics) -> None:
        self.events.append('METRICS')
        self.processed.append(metrics.processed)
        self.throttled = metrics.throttled


def test_each_scroll_delivers_its_posts_before_the_next(linkedin: FakeLinkedin) -> None:
    _serve(linkedin, [1, 2], [3, 4], [5])

    run = Run(linkedin, limit=5)

    assert run.posts == [1, 2, 3, 4, 5]
    assert run.requests_before == [0, 0, 1, 1, 2]
    assert run.processed == [2, 4, 5]
    assert run.events == [
        'BEGIN', 'POST', 'POST', 'METRICS', 'POST', 'POST', 'METRICS', 'POST', 'METRICS', 'END',
    ]  # fmt: skip


def test_the_results_end_after_three_scrolls_that_bring_no_new_post(
    linkedin: FakeLinkedin, caplog: pytest.LogCaptureFixture
) -> None:
    # A batch of posts already shown is as empty as one of none, and a new post starts over
    _serve(linkedin, [1, 2], [2, 1], [1], [3], [3])

    run = Run(linkedin)

    assert run.posts == [1, 2, 3]
    assert run.processed == [2, 3]
    # The three that led to post 3, then the one that repeats it and two that bring nothing
    assert run.requests == 6
    assert 'No new post after 3 scrolls' in caplog.text


def test_posts_out_of_order_do_not_end_the_search(linkedin: FakeLinkedin) -> None:
    linkedin.posts = pages.scrollable_posts(
        pages.numbered_post(1, '2026-11-20T09:30:15'), pages.numbered_post(2, '2026-01-02T00:00:00')
    )
    linkedin.post_batches = [
        (pages.numbered_post(3, '2025-06-01T00:00:00'),),
        (pages.numbered_post(4, '2026-11-22T00:00:00'),),
    ]

    assert Run(linkedin, limit=4).posts == [1, 2, 3, 4]


def test_cards_the_page_drops_are_neither_lost_nor_delivered_again(linkedin: FakeLinkedin) -> None:
    _serve(linkedin, [1, 2], [3, 4], [5, 6], [1, 6, 7], is_virtualized=True)

    assert Run(linkedin, limit=7).posts == [1, 2, 3, 4, 5, 6, 7]


def test_a_slow_answer_is_no_empty_scroll(
    linkedin: FakeLinkedin, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(posts_strategy, 'SCROLL_TIMEOUT', 4)
    monkeypatch.setattr(posts_strategy, 'MAX_EMPTY_SCROLLS', 1)
    linkedin.posts_delay = 1.5
    _serve(linkedin, [1, 2], [3])

    assert Run(linkedin, limit=3).posts == [1, 2, 3]


def test_a_refused_scroll_is_asked_for_again(
    linkedin: FakeLinkedin, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Opening the page leaves room for one request, as a long search would: the refusals are only
    # seen because the search makes room for its own
    monkeypatch.setattr(authenticated_strategy, 'RESOURCE_TIMING_BUFFER_SIZE', 1)
    monkeypatch.setattr(posts_strategy, 'MAX_EMPTY_SCROLLS', 1)
    _serve(linkedin, [1, 2], [3], [4])
    # More refusals than there are waits: the second batch needs the waits back
    linkedin.post_refusals = {1: 2, 2: 2}

    run = Run(linkedin, limit=4)

    assert run.posts == [1, 2, 3, 4]
    # The refused ones, and one for each batch
    assert run.requests == 4 + 2
    assert run.throttled == 4
    assert caplog.text.count('before asking again') == 4
    assert 'slow_mo' not in caplog.text


def test_a_search_throttled_past_every_wait_keeps_its_posts(
    linkedin: FakeLinkedin, caplog: pytest.LogCaptureFixture
) -> None:
    _serve(linkedin, [1, 2], [3], [4])
    linkedin.post_refusals = {2: 100}

    run = Run(linkedin)

    assert run.posts == [1, 2, 3]
    assert run.requests == 1 + 4
    assert run.throttled == 4
    assert run.events[-2:] == ['METRICS', 'END']
    assert 'Raise slow_mo' in caplog.text


def test_a_session_lost_while_scrolling_is_rebuilt_without_repeating_a_post(
    linkedin: FakeLinkedin,
) -> None:
    # As many batches before the loss as the empty scrolls that end a search: the scrolls through
    # them again bring no new post, and are not its end
    _serve(linkedin, [1], [2], [3], [4], [5])
    linkedin.post_sign_outs = {4}

    run = Run(linkedin, limit=5)

    assert run.posts == [1, 2, 3, 4, 5]
    assert run.events.count('BEGIN') == 1
    assert run.events[-1] == 'END'
    # Opened again without a session, then with the one rebuilt
    assert linkedin.requested.count(RESULTS) == 1 + 2


def test_a_limit_reached_within_a_batch_ends_the_search(
    linkedin: FakeLinkedin, caplog: pytest.LogCaptureFixture
) -> None:
    _serve(linkedin, [1, 2], [3, 4, 5], [6])

    run = Run(linkedin, limit=4)

    assert run.posts == [1, 2, 3, 4]
    assert run.processed == [2, 4]
    assert run.requests == 1
    assert 'Query limit reached' in caplog.text


def test_a_search_without_a_limit_ends_at_the_ceiling(
    linkedin: FakeLinkedin, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(posts_strategy, 'MAX_POSTS_CEILING', 3)
    _serve(linkedin, [1, 2], [3, 4], [5])

    run = Run(linkedin, limit=0)

    assert run.posts == [1, 2, 3]
    assert run.requests == 1
    assert 'Reached the ceiling of 3 posts' in caplog.text


def test_cards_that_fail_in_a_row_across_scrolls_end_the_run(linkedin: FakeLinkedin) -> None:
    unreadable = [pages.unreadable_post(f'k{index}') for index in range(5)]
    linkedin.posts = pages.scrollable_posts(pages.numbered_post(1), *unreadable[:3])
    linkedin.post_batches = [tuple(unreadable[3:])]

    with pytest.raises(PageStructureError, match='5 posts in a row failed'):
        Run(linkedin)
