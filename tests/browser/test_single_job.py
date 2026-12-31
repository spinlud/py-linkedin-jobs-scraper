from __future__ import annotations

import asyncio
import logging

import pytest

from linkedin_jobs_scraper import LinkedinScraper
from linkedin_jobs_scraper.events import EventData, EventNotFound, Events

from .events import record_events
from .fake_linkedin import FakeLinkedin


def test_a_single_job_is_delivered_from_its_own_page(linkedin: FakeLinkedin) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_job('4438239210', apply_link=True)

    assert events == [
        (
            Events.DATA,
            EventData(
                job_id='4438239210',
                link='https://www.linkedin.com/jobs/view/4438239210',
                apply_link='https://www.ycombinator.com/companies/kapa-ai/jobs/'
                'JPE2ofG-software-engineer-full-stack?utm_source=syn_li',
                title='Junior Software Engineer',
                company='Lexroom',
                company_link='https://www.linkedin.com/company/lex-room/life/',
                company_employee_count='201-500 employees',
                company_img_link='https://media.licdn.com/dms/image/v2/D4D0BAQGnw939z1kvYw/'
                'lex_room_logo',
                place='Milan, Lombardy, Italy',
                description='Lexroom is building the AI platform where legal work gets done.',
                description_html='<div><p class="x">Lexroom is building the AI platform where '
                'legal work gets done.</p></div>',
                date='2026-11-18',
                date_text='Reposted 5 days ago',
                insights=['Hybrid', 'Full-time'],
                salary='30K EUR/yr - 50K EUR/yr',
                applicant_count='Over 100 people clicked apply',
                reposted=True,
                is_verified=True,
                is_promoted=True,
                company_industry='Technology, Information and Internet',
                company_followers='36,320 followers',
                company_linkedin_members='330 on LinkedIn',
                company_description='Lexroom builds software for lawyers.',
                job_post_benefits=['Commuter benefits', 'Disability insurance', '401(k)'],
            ),
        )
    ]
    assert linkedin.requested == ['/', '/jobs/view/4438239210/']


def test_a_single_job_scraped_async_delivers_its_pills(linkedin: FakeLinkedin) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    delivered: list[EventData] = []
    scraper.on(Events.DATA, delivered.append)

    asyncio.run(scraper.scrape_job_async('4438239210'))

    assert [(data.salary, data.insights) for data in delivered] == [
        ('30K EUR/yr - 50K EUR/yr', ['Hybrid', 'Full-time'])
    ]


def test_the_jobs_suggested_under_a_single_job_do_not_mark_it(linkedin: FakeLinkedin) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    delivered: list[EventData] = []
    scraper.on(Events.DATA, delivered.append)

    scraper.scrape_job('4493630969')

    (data,) = delivered
    assert (data.is_verified, data.is_promoted) == (False, False)
    assert (data.is_actively_reviewing, data.is_early_applicant) == (None, None)
    assert (data.company_industry, data.company_followers, data.company_linkedin_members) == (
        'Technology, Information and Internet',
        '36,320 followers',
        '330 on LinkedIn',
    )
    assert data.job_post_benefits == ['Commuter benefits', 'Disability insurance', '401(k)']
    assert data.benefits == []


def test_a_job_that_was_taken_down_is_not_found(linkedin: FakeLinkedin) -> None:
    scraper = LinkedinScraper(slow_mo=0.2)
    events = record_events(scraper)

    scraper.scrape_job('1')

    assert events == [(Events.NOT_FOUND, EventNotFound(job_id='1'))]
    assert linkedin.requested == ['/', '/jobs/view/1/']


@pytest.mark.parametrize('lang, warnings', [('en-US', 0), ('fr-FR', 1)])
def test_a_single_job_warns_when_the_account_is_not_in_english(
    linkedin: FakeLinkedin, caplog: pytest.LogCaptureFixture, lang: str, warnings: int
) -> None:
    linkedin.lang = lang
    scraper = LinkedinScraper(slow_mo=0.2)

    with caplog.at_level(logging.WARNING):
        scraper.scrape_job('4438239210')

    assert sum('not English' in message for message in caplog.messages) == warnings
