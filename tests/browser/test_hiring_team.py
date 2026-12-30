"""The people one can reach out to load after the rest of a job's details: a job is read once they
have, and only the group of its hiring team reaches the record."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from typing import TypeAlias

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import EventData, Events, HiringTeamMember
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies.authenticated_strategy import AuthenticatedStrategy
from linkedin_jobs_scraper.utils.browser import Page, open_browser
from linkedin_jobs_scraper.utils.job_record import RawJobDetails, parse_job_details
from tests.unit.test_job_details import PILL_HREF, SAFETY_HREF

from . import pages
from .fake_linkedin import FakeLinkedin
from .test_search import VERIFIED

JOB_ID = '4438239210'
WARNING = 'its hiring team is unknown'

ADA = HiringTeamMember(
    name='Ada Example',
    headline='Founding AI Engineer | Ex-Roblox',
    profile_link='https://www.linkedin.com/in/ada-example/',
    connection_degree='3rd+',
    role='Job poster',
)
ADA_CARD = pages.person(ADA.name, ADA.headline, 'ada-example', role=ADA.role)
ZOE = HiringTeamMember(name='Zoé Sample', headline='Recruiter', connection_degree='2nd')
ZOE_CARD = pages.person(ZOE.name, ZOE.headline, degree='• 2nd', badge='Premium')
ALUMNI = pages.people_group(
    pages.person('Max Other', 'Engineer', 'max-other'), heading='People from your school'
)
BEA_LINK = 'https://www.linkedin.com/in/bea-example/'
# Two profile links and their "Message" links, all in one element
BARE_LINKS = (
    ADA_CARD.strip().removesuffix('</div>')
    + pages.person(ADA.name, ADA.headline, 'bea-example', role=ADA.role).strip()[len('<div>') :]
)
FILLED = pages.people(pages.people_group(ADA_CARD))

Scrape: TypeAlias = Callable[[LinkedinScraper], None]


def _search(scraper: LinkedinScraper) -> None:
    options = QueryOptions(locations=['103350119'], limit=1)
    scraper.run(Query(query='engineer', options=options))


def _single_job(scraper: LinkedinScraper) -> None:
    scraper.scrape_job(JOB_ID)


def _delivered(scrape: Scrape) -> list[EventData]:
    scraper = LinkedinScraper(slow_mo=0.2)
    delivered: list[EventData] = []
    scraper.on(Events.DATA, delivered.append)
    scrape(scraper)
    return delivered


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [message for message in caplog.messages if WARNING in message]


@pytest.fixture
def short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each job waits two seconds for its details, to fit the test's time"""
    read_job_details = AuthenticatedStrategy._read_job_details

    async def read_quickly(page: Page, job_id: str, _timeout: float = 5) -> RawJobDetails | None:
        return await read_job_details(page, job_id, 2)

    monkeypatch.setattr(AuthenticatedStrategy, '_read_job_details', read_quickly)


@pytest.mark.parametrize('later, team', [(FILLED, [ADA]), ('', [])], ids=['filled', 'emptied'])
def test_a_job_is_read_once_its_people_have_loaded(
    linkedin: FakeLinkedin,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    later: str,
    team: list[HiringTeamMember],
) -> None:
    settled: list[bool] = []
    read_job_details = AuthenticatedStrategy._read_job_details

    async def recorded(page: Page, job_id: str, timeout: float = 5) -> RawJobDetails | None:
        raw = await read_job_details(page, job_id, timeout)
        settled.append(raw is not None and raw['people_settled'])
        return raw

    monkeypatch.setattr(AuthenticatedStrategy, '_read_job_details', recorded)
    linkedin.people_slot = pages.PeopleSlot(pages.PEOPLE_SKELETON, later)

    with caplog.at_level(logging.WARNING):
        (data,) = _delivered(_single_job)

    assert settled == [True]
    assert data.hiring_team == team
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    'scrape, contents',
    [(_search, pages.PEOPLE_SKELETON), (_single_job, pages.PEOPLE_SKELETON), (_single_job, None)],
    ids=['search, skeleton', 'single job, skeleton', 'single job, no slot'],
)
def test_a_job_whose_people_never_load_is_delivered_with_a_warning(
    linkedin: FakeLinkedin,
    caplog: pytest.LogCaptureFixture,
    short_wait: None,
    scrape: Scrape,
    contents: str | None,
) -> None:
    linkedin.people_slot = pages.PeopleSlot(contents)

    with caplog.at_level(logging.WARNING):
        (data,) = _delivered(scrape)

    assert data.job_id == JOB_ID
    assert data.company_employee_count == '201-500 employees'
    assert data.hiring_team == []
    (warning,) = _warnings(caplog)
    assert JOB_ID in warning


def test_a_skipped_job_does_not_warn_about_its_people(
    linkedin: FakeLinkedin, caplog: pytest.LogCaptureFixture, short_wait: None
) -> None:
    linkedin.search = pages.search(cards=pages.UNMARKED_CARDS)
    linkedin.people_slot = pages.PeopleSlot(pages.PEOPLE_SKELETON)
    options = QueryOptions(locations=['103350119'], limit=1, skip_promoted_jobs=True)

    with caplog.at_level(logging.WARNING):
        (data,) = _delivered(lambda scraper: scraper.run(Query(query='engineer', options=options)))

    (warning,) = _warnings(caplog)
    assert data.job_id in warning


def test_the_hiring_team_of_a_searched_job_changes_nothing_else(linkedin: FakeLinkedin) -> None:
    # It loads after the rest of the details, so the search has waited for it too
    linkedin.people_slot = pages.PeopleSlot(pages.PEOPLE_SKELETON, FILLED)

    assert _delivered(_search) == [VERIFIED._replace(apply_link='', hiring_team=[ADA])]


def _read(*htmls: str) -> list[RawJobDetails]:
    """The details of the job in each document, all read in one browser: a launch is slow"""

    async def run() -> list[RawJobDetails | None]:
        async with open_browser() as page:
            details = []
            for html in htmls:
                await page.set_content(html)
                details.append(
                    await AuthenticatedStrategy._read_job_details(page, JOB_ID, timeout=2)
                )
            return details

    raws = [raw for raw in asyncio.run(run()) if raw is not None]
    assert len(raws) == len(htmls)
    return raws


def _data(raw: RawJobDetails) -> EventData:
    return parse_job_details(raw, datetime(2026, 11, 23)).event_data()


def test_the_hiring_team_is_told_from_the_other_people() -> None:
    cases = {
        'two members': (pages.people_group(ADA_CARD, ZOE_CARD), [ADA, ZOE]),
        'two members in a list': (
            pages.people_group(f'<div>{ADA_CARD}{ZOE_CARD}</div>'),
            [ADA, ZOE],
        ),
        'two members with no box of their own': (
            pages.people_group(BARE_LINKS),
            [ADA, ADA._replace(profile_link=BEA_LINK)],
        ),
        'no link': (pages.people_group(ZOE_CARD), [ZOE]),
        'another group': (ALUMNI, []),
        'after another group': (ALUMNI + pages.people_group(ADA_CARD), [ADA]),
        'before another group': (pages.people_group(ADA_CARD) + ALUMNI, [ADA]),
        'groups in one container': (
            pages.people_group(ADA_CARD, '<p>Your connections</p>', ZOE_CARD),
            [ADA],
        ),
    }

    raws = _read(
        *(
            pages.job_details(JOB_ID, people_slot=pages.PeopleSlot(pages.people(groups)))
            for groups, _ in cases.values()
        )
    )

    teams = {case: _data(raw).hiring_team for case, raw in zip(cases, raws, strict=True)}
    assert teams == {case: team for case, (_, team) in cases.items()}


def test_the_controls_beside_the_people_are_not_read_as_people() -> None:
    # Their labels lie in no paragraph on the pages seen live
    contents = FILLED.replace('>Message</a>', '><p>Message</p></a>').replace(
        '>Show all</a>', '><p>Show all</p></a>'
    )
    (raw,) = _read(pages.job_details(JOB_ID, people_slot=pages.PeopleSlot(contents)))

    (group,) = raw['people_groups']
    assert [[text.strip() for text in member['texts']] for member in group['members']] == [
        [ADA.name, '• 3rd+', ADA.headline, ADA.role]
    ]


def test_people_never_pass_for_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    # A top card with none of what the slot could stand in for
    monkeypatch.setitem(
        pages.JOBS,
        JOB_ID,
        {
            **pages.JOBS[JOB_ID],
            'top_texts': ['Lexroom', 'Junior Software Engineer'],
            'anchors': pages.JOBS[JOB_ID]['anchors'][:3],
            'button_labels': [],
            'image_labels': [],
            'company_img': '',
        },
    )
    controls = f"""
        <a href="{PILL_HREF.format(JOB_ID)}">$100K/yr - $150K/yr</a>
        <a href="{PILL_HREF.format(JOB_ID)}">Remote</a>
        <a href="{SAFETY_HREF}" aria-label="Apply on company website">Apply</a>
        <button aria-label="Easy Apply to this job">Easy Apply</button>
    """
    decoy = pages.person(
        'Ada Example',
        'Rome · Reposted 2 days ago · 12 applicants',
        'ada-example',
        role='Promoted · Actively reviewing applicants',
        badge='Verified job',
    )
    filled = pages.people(pages.people_group(decoy, controls))

    without_people, with_people = _read(
        pages.job_details(JOB_ID),
        pages.job_details(JOB_ID, people_slot=pages.PeopleSlot(filled)),
    )

    (member,) = _data(with_people).hiring_team
    assert member.headline == 'Rome · Reposted 2 days ago · 12 applicants'
    assert _data(with_people)._replace(hiring_team=[]) == _data(without_people)
    assert {**with_people, 'people_groups': []} == without_people
