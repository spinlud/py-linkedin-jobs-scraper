"""Offline tests for the raw detail panel -> EventData seam.

Every input is a string captured from the detail panel of LinkedIn's jobs search-results page
and from the single job page /jobs/view/<id>/.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from linkedin_jobs_scraper.events import EventData, HiringTeamMember
from linkedin_jobs_scraper.utils.job_record import (
    JobDetails,
    RawAnchor,
    RawJobDetails,
    RawJobRecord,
    RawPeopleGroup,
    RawPerson,
    parse_job_details,
    parse_job_record,
)

NOW = datetime(2026, 11, 23, 18, 30)

PILL_HREF = (
    'https://www.linkedin.com/jobs/search-results/?currentJobId={}&eBP=NOT_ELIGIBLE_FOR_CHARGING'
)
PREMIUM_HREF = 'https://www.linkedin.com/premium/products/?upsellOrderOrigin=Tracking'
SAFETY_HREF = (
    'https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fwww%2Eycombinator%2Ecom%2F'
    'companies%2Fkapa-ai%2Fjobs%2FJPE2ofG-software-engineer-full-stack%3Futm_source%3D'
    'syn_li&urlhash=LMDb&mt=sVOR7orzfqXd_Mbv33UVITF2JI0VfDfn'
)


def pill(job_id: str, text: str) -> RawAnchor:
    return {'text': text, 'href': PILL_HREF.format(job_id), 'label': ''}


def details(job_id: str, top_line: str) -> RawJobDetails:
    return {
        'job_id': job_id,
        'top_texts': [
            'Lexroom',
            'Junior Software Engineer ',
            top_line,
            'Promoted by hirer · Responses managed off LinkedIn',
            'Get AI-powered advice on this job and more exclusive features with Premium.',
        ],
        'anchors': [
            {
                'text': 'Lexroom',
                'href': 'https://www.linkedin.com/company/lex-room/life/',
                'label': 'Company, Lexroom.',
            },
            {
                'text': 'Lexroom',
                'href': 'https://www.linkedin.com/company/lex-room/life/',
                'label': '',
            },
            {
                'text': 'Junior Software Engineer',
                'href': f'https://www.linkedin.com/jobs/view/{job_id}/?trackingId=INHU',
                'label': '',
            },
            pill(job_id, '30K EUR/yr - 50K EUR/yr'),
            pill(job_id, 'Hybrid'),
            pill(job_id, 'Full-time'),
            {'text': 'Activate Premium for €0', 'href': PREMIUM_HREF, 'label': ''},
        ],
        'button_labels': ['More options', 'Apply on company website', 'Save the job'],
        'image_labels': ['Company logo for, Lexroom.'],
        'company_img': 'https://media.licdn.com/dms/image/v2/D4D0BAQGnw939z1kvYw/lex_room_logo',
        'description_text': 'About the job\n\nLexroom is building the AI platform where legal work gets done.',
        'description_html': '<div><h2 class="cfsjq5">About the job</h2><p class="x">Lexroom is '
        'building the AI platform where legal work gets done.</p></div>',
        'about_texts': [
            'About the job',
            'Benefits found in job post',
            'Commuter benefits, Disability insurance, 401(k)',
        ],
        'company_texts': [
            'Lexroom',
            '36,320 followers',
            'Follow',
            'Technology, Information and Internet',
            ' • ',
            '201-500 employees',
            ' • ',
            '330 on LinkedIn',
        ],
        'company_description_text': 'Lexroom builds software for lawyers.… more',
        'people_settled': True,
        'people_groups': [],
    }


REPOSTED: RawJobDetails = {
    **details(
        '4438239210',
        'Milan, Lombardy, Italy · Reposted 5 days ago · Over 100 people clicked apply',
    ),
    'image_labels': ['Company logo for, Lexroom.', 'Verified job'],
}
FRESH = details('4492629290', 'Padua, Veneto, Italy · 3 hours ago · 13 applicants')


def test_top_line_of_a_reposted_job() -> None:
    job = parse_job_details(REPOSTED, NOW)
    assert job.place == 'Milan, Lombardy, Italy'
    assert job.date_text == 'Reposted 5 days ago'
    assert job.date == '2026-11-18'
    assert job.reposted is True
    assert job.applicant_count == 'Over 100 people clicked apply'


def test_top_line_of_a_fresh_job() -> None:
    job = parse_job_details(FRESH, NOW)
    assert job.place == 'Padua, Veneto, Italy'
    assert job.date_text == '3 hours ago'
    assert job.date == '2026-11-23'
    assert job.reposted is False
    assert job.applicant_count == '13 applicants'


@pytest.mark.parametrize(
    'top_line, place, date_text, applicant_count',
    [
        (
            'Italy · 1 year ago · Over 100 people clicked apply',
            'Italy',
            '1 year ago',
            'Over 100 people clicked apply',
        ),
        (
            'Bologna, Emilia-Romagna, Italy · 5 days ago · 94 people clicked apply',
            'Bologna, Emilia-Romagna, Italy',
            '5 days ago',
            '94 people clicked apply',
        ),
        (
            'Milan, Lombardy, Italy · 3 weeks ago · Over 100 applicants',
            'Milan, Lombardy, Italy',
            '3 weeks ago',
            'Over 100 applicants',
        ),
        ('Milan, Lombardy, Italy · 2 days ago', 'Milan, Lombardy, Italy', '2 days ago', ''),
        ('Milan, Lombardy, Italy · 12 applicants', 'Milan, Lombardy, Italy', '', '12 applicants'),
        ('2 days ago · 12 applicants', '', '2 days ago', '12 applicants'),
    ],
)
def test_top_line_segments_may_be_missing(
    top_line: str, place: str, date_text: str, applicant_count: str
) -> None:
    job = parse_job_details(details('1', top_line), NOW)
    assert (job.place, job.date_text, job.applicant_count) == (place, date_text, applicant_count)


@pytest.mark.parametrize(
    'date_text, date',
    [
        ('Reposted 12 minutes ago', '2026-11-23'),
        ('3 hours ago', '2026-11-23'),
        ('1 day ago', '2026-11-22'),
        ('Reposted 2 weeks ago', '2026-11-09'),
        ('4 months ago', '2026-07-26'),
        ('1 year ago', '2025-11-23'),
    ],
)
def test_dates_are_approximated_from_the_relative_text(date_text: str, date: str) -> None:
    job = parse_job_details(details('1', f'Italy · {date_text} · 10 applicants'), NOW)
    assert (job.date_text, job.date) == (date_text, date)


def test_a_panel_without_a_top_line_yields_empty_fields() -> None:
    raw: RawJobDetails = {**FRESH, 'top_texts': ['CardTrader', 'Senior Full Stack Developer']}
    job = parse_job_details(raw, NOW)
    assert (job.place, job.date_text, job.date, job.applicant_count, job.reposted) == (
        '',
        '',
        '',
        '',
        False,
    )


TOP_LINE = 'Milan, Lombardy, Italy · 2 days ago · 12 applicants'
PREMIUM_TEXT = 'Get AI-powered advice on this job and more exclusive features with Premium.'


def _with_top_texts(*texts: str) -> RawJobDetails:
    return {**FRESH, 'top_texts': ['Lexroom', 'Junior Software Engineer ', *texts]}


@pytest.mark.parametrize(
    'following',
    [
        ('Promoted by hirer · Responses managed off LinkedIn', PREMIUM_TEXT),
        ('Promoted by hirer', PREMIUM_TEXT),
        ('Promoted',),
        ('Responses managed off LinkedIn · Promoted by hirer', PREMIUM_TEXT),
        (' \n', 'Promoted by hirer'),
    ],
)
def test_a_marker_in_the_status_line_flags_the_job_as_promoted(following: tuple[str, ...]) -> None:
    job = parse_job_details(_with_top_texts(TOP_LINE, *following), NOW)
    assert job.promoted is True
    assert (job.place, job.date_text, job.applicant_count) == (
        'Milan, Lombardy, Italy',
        '2 days ago',
        '12 applicants',
    )


@pytest.mark.parametrize(
    'texts',
    [
        (TOP_LINE, 'Responses managed off LinkedIn', PREMIUM_TEXT),
        (TOP_LINE,),
        ('Promoted by hirer', PREMIUM_TEXT),
        (f'{TOP_LINE} · Promoted by hirer',),
        (TOP_LINE, 'Responses managed off LinkedIn', 'Promoted by hirer'),
        (TOP_LINE, 'Promoted to Senior Manager'),
    ],
    ids=[
        'status line without the marker',
        'no status line',
        'no top line',
        'marker in the top line',
        'marker in a later headline',
        'longer text starting like the marker',
    ],
)
def test_a_job_without_a_marker_in_the_status_line_is_not_promoted(texts: tuple[str, ...]) -> None:
    assert parse_job_details(_with_top_texts(*texts), NOW).promoted is False


def test_a_marker_in_the_description_does_not_flag_the_job_as_promoted() -> None:
    raw: RawJobDetails = {
        **_with_top_texts(TOP_LINE),
        'description_text': 'About the job\n\nPromoted by hirer',
        'description_html': '<h2>About the job</h2><p>Promoted by hirer</p>',
    }
    assert parse_job_details(raw, NOW).promoted is False


def test_salary_pill_is_separated_from_the_insights() -> None:
    job = parse_job_details(REPOSTED, NOW)
    assert job.salary == '30K EUR/yr - 50K EUR/yr'
    assert job.insights == ['Hybrid', 'Full-time']


def test_without_a_salary_pill_every_pill_is_an_insight() -> None:
    raw: RawJobDetails = {
        **FRESH,
        'anchors': [
            pill('4492629290', 'On-site'),
            pill('4492629290', 'Full-time'),
            pill('4492629290', 'IV Therapy'),
        ],
    }
    job = parse_job_details(raw, NOW)
    assert job.salary == ''
    assert job.insights == ['On-site', 'Full-time', 'IV Therapy']


def test_dollar_salary_pill() -> None:
    raw: RawJobDetails = {
        **FRESH,
        'anchors': [pill('4492629290', '$100K/yr - $150K/yr'), pill('4492629290', 'Remote')],
    }
    job = parse_job_details(raw, NOW)
    assert (job.salary, job.insights) == ('$100K/yr - $150K/yr', ['Remote'])


def test_pills_of_the_single_job_page_point_at_the_job_view() -> None:
    raw: RawJobDetails = {
        **FRESH,
        'anchors': [
            {
                'text': 'On-site',
                'href': 'https://www.linkedin.com/jobs/view/4492629290/',
                'label': '',
            },
            {
                'text': 'Full-time',
                'href': 'https://www.linkedin.com/jobs/view/4492629290/',
                'label': '',
            },
        ],
    }
    assert parse_job_details(raw, NOW).insights == ['On-site', 'Full-time']


# The anchors of the single job page, whose pills link to LinkedIn's bare origin
ORIGIN_HREF = 'https://www.linkedin.com/'
SINGLE_JOB_SALARY: RawAnchor = {'text': '$185K/yr - $220K/yr', 'href': ORIGIN_HREF, 'label': ''}
SINGLE_JOB: RawJobDetails = {
    **details('4500490256', 'United States · 2 days ago · 12 applicants'),
    'top_texts': ['Lantern', 'Software Engineer', 'United States · 2 days ago · 12 applicants'],
    'anchors': [
        {
            'text': 'Lantern',
            'href': 'https://www.linkedin.com/company/lanternhq/life/',
            'label': 'Company, Lantern.',
        },
        SINGLE_JOB_SALARY,
        {'text': 'On-site', 'href': ORIGIN_HREF, 'label': ''},
        {'text': 'Full-time', 'href': ORIGIN_HREF, 'label': ''},
        {
            'text': 'Apply',
            'href': 'https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample%2Ecom%2Fjobs',
            'label': 'Apply on company website',
        },
        {'text': 'Unlock Premium free trial', 'href': PREMIUM_HREF, 'label': ''},
        {'text': 'Unlock Premium free trial', 'href': PREMIUM_HREF, 'label': ''},
        {'text': 'Jane Doe', 'href': 'https://www.linkedin.com/in/jane-doe-example/', 'label': ''},
        {
            'text': 'Message',
            'href': 'https://www.linkedin.com/messaging/compose/'
            '?jobPostingUrn=urn%3Ali%3Afsd_jobPosting%3A4500490256',
            'label': 'Message',
        },
    ],
}


def test_pills_of_the_single_job_page_point_at_the_bare_origin() -> None:
    job = parse_job_details(SINGLE_JOB, NOW)
    assert job.salary == '$185K/yr - $220K/yr'
    assert job.insights == ['On-site', 'Full-time']


def test_a_single_job_page_without_a_salary_pill() -> None:
    raw: RawJobDetails = {
        **SINGLE_JOB,
        'anchors': [anchor for anchor in SINGLE_JOB['anchors'] if anchor != SINGLE_JOB_SALARY],
    }
    job = parse_job_details(raw, NOW)
    assert job.salary == ''
    assert job.insights == ['On-site', 'Full-time']


@pytest.mark.parametrize(
    'anchor',
    [
        {'text': 'Software Engineer', 'href': ORIGIN_HREF, 'label': ''},
        {'text': 'Home', 'href': ORIGIN_HREF, 'label': 'Home, 1 new notification'},
    ],
    ids=['title', 'labelled navigation link'],
)
def test_a_bare_origin_link_that_is_no_pill(anchor: RawAnchor) -> None:
    raw: RawJobDetails = {**SINGLE_JOB, 'anchors': [anchor, *SINGLE_JOB['anchors']]}
    job = parse_job_details(raw, NOW)
    assert job.salary == '$185K/yr - $220K/yr'
    assert job.insights == ['On-site', 'Full-time']


def test_an_external_job_decodes_its_safety_redirect() -> None:
    raw: RawJobDetails = {
        **REPOSTED,
        'anchors': [
            *REPOSTED['anchors'],
            {'text': 'Apply', 'href': SAFETY_HREF, 'label': 'Apply on company website'},
        ],
        'button_labels': ['More options', 'Save the job'],
    }
    job = parse_job_details(raw, NOW)
    assert job.is_easy_apply is False
    assert job.apply_link == (
        'https://www.ycombinator.com/companies/kapa-ai/jobs/'
        'JPE2ofG-software-engineer-full-stack?utm_source=syn_li'
    )


def test_an_external_apply_button_has_no_link_to_decode() -> None:
    job = parse_job_details(REPOSTED, NOW)
    assert (job.is_easy_apply, job.apply_link) == (False, '')


def test_an_easy_apply_job() -> None:
    raw: RawJobDetails = {
        **FRESH,
        'button_labels': ['More options', 'Easy Apply to this job', 'Save the job'],
    }
    job = parse_job_details(raw, NOW)
    assert (job.is_easy_apply, job.apply_link) == (True, '')


def test_company_fields() -> None:
    job = parse_job_details(REPOSTED, NOW)
    assert job.company == 'Lexroom'
    assert job.title == 'Junior Software Engineer'
    assert job.company_link == 'https://www.linkedin.com/company/lex-room/life/'
    assert job.company_employee_count == '201-500 employees'


def test_description_drops_the_heading() -> None:
    job = parse_job_details(REPOSTED, NOW)
    assert job.description == 'Lexroom is building the AI platform where legal work gets done.'
    assert job.description_html == (
        '<div><p class="x">Lexroom is building the AI platform where '
        'legal work gets done.</p></div>'
    )


def test_description_drops_the_expand_toggle() -> None:
    raw: RawJobDetails = {
        **REPOSTED,
        'description_text': 'Provide coordinated, family-centered nursing care.\n… more',
        'description_html': '<p class="cfsjxw">Provide coordinated, family-centered nursing care.</p>'
        '<button class="cfska5 cfska4" type="button"><span>… more</span></button>',
    }
    job = parse_job_details(raw, NOW)
    assert job.description == 'Provide coordinated, family-centered nursing care.'
    assert (
        job.description_html
        == '<p class="cfsjxw">Provide coordinated, family-centered nursing care.</p>'
    )


def test_card_and_panel_merge_into_event_data() -> None:
    card: RawJobRecord = {
        'job_id': '4438239210',
        'card_texts': [
            'Junior Software Engineer (Verified job)\nJunior Software Engineer ',
            'Lexroom',
            'Milan (Hybrid)',
            '30K EUR/yr - 50K EUR/yr',
            'Viewed',
            ' · ',
            'Promoted',
        ],
        'card_labels': ['More options', 'Dismiss Junior Software Engineer job'],
        'card_img': 'https://media.licdn.com/card.png',
    }
    data = parse_job_record(card).event_data(
        query='q', location='Italy', job_index=0, details=parse_job_details(REPOSTED, NOW)
    )
    assert data.place == 'Milan (Hybrid)'
    assert data.company_img_link == 'https://media.licdn.com/card.png'
    assert data.description.startswith('Lexroom is building')
    assert data.date_text == 'Reposted 5 days ago'
    assert data.salary == '30K EUR/yr - 50K EUR/yr'
    assert data.company_link == 'https://www.linkedin.com/company/lex-room/life/'
    assert data.link == 'https://www.linkedin.com/jobs/view/4438239210'


def test_single_job_event_data_comes_from_the_panel_alone() -> None:
    data = parse_job_details(REPOSTED, NOW).event_data()
    assert data.job_id == '4438239210'
    assert (data.title, data.company, data.place) == (
        'Junior Software Engineer',
        'Lexroom',
        'Milan, Lombardy, Italy',
    )
    assert data.link == 'https://www.linkedin.com/jobs/view/4438239210'
    assert data.applicant_count == 'Over 100 people clicked apply'
    assert data.benefits == []


def _card_with(*metadata: str) -> RawJobRecord:
    return {
        'job_id': '1',
        'card_texts': [
            'Registered Nurse',
            'Biograph',
            'San Mateo, CA (On-site)',
            *metadata,
            'Posted 2 months ago\n2 months ago',
        ],
        'card_labels': [],
        'card_img': '',
    }


@pytest.mark.parametrize(
    'metadata, benefits',
    [
        (
            ('Primary Care', ' • ', 'Day', ' • ', 'Medical, Vision, Dental, 401(k), +1 benefit'),
            ['Medical', 'Vision', 'Dental', '401(k)'],
        ),
        (('Aesthetic', ' • ', '401(k) benefit'), ['401(k)']),
        (('IV Therapy', ' • ', 'Day', ' • ', 'Medical benefit'), ['Medical']),
        (
            ('Wound Care +1', ' • ', 'Medical, Vision, Dental, 401(k)'),
            ['Medical', 'Vision', 'Dental', '401(k)'],
        ),
        (
            (
                '$85K/yr - $95K/yr',
                ' • ',
                'Obstetrics & Gynecology',
                ' • ',
                'Day',
                ' • ',
                'Medical, Vision, Dental',
            ),
            ['Medical', 'Vision', 'Dental'],
        ),
        (('Telehealth +1', ' • ', 'Day', ' • ', 'Medical, 401(k)'), ['Medical', '401(k)']),
        (('Primary Care', ' • ', '9 benefits'), []),
        (('Medical-Surgical +1', ' • ', 'Night'), []),
        ((), []),
    ],
)
def test_benefits_come_from_the_card_pill(metadata: tuple[str, ...], benefits: list[str]) -> None:
    data = parse_job_record(_card_with(*metadata)).event_data(query='', location='', job_index=0)
    assert data.benefits == benefits


def _with_company(*texts: str) -> RawJobDetails:
    return {**FRESH, 'company_texts': ['Lexroom', '36,320 followers', 'Follow', *texts]}


@pytest.mark.parametrize(
    'raw, industry, employees, members',
    [
        (FRESH, 'Technology, Information and Internet', '201-500 employees', '330 on LinkedIn'),
        (
            _with_company('Restaurants', ' • ', '10001+ employees', ' • ', '3,673 on LinkedIn'),
            'Restaurants',
            '10001+ employees',
            '3,673 on LinkedIn',
        ),
        (
            _with_company('Retail', ' • ', '2-10 employees', ' • ', '0 on LinkedIn', ' ', 'Apply'),
            'Retail',
            '2-10 employees',
            '0 on LinkedIn',
        ),
        (
            _with_company('2-10 employees', ' • ', '19 on LinkedIn'),
            '',
            '2-10 employees',
            '19 on LinkedIn',
        ),
        (_with_company('2-10 employees'), '', '2-10 employees', ''),
        (_with_company('Retail', ' • ', '2-10 employees'), 'Retail', '2-10 employees', ''),
        (
            _with_company('Retail', ' • ', 'Italy', ' • ', '2-10 employees'),
            '',
            '2-10 employees',
            '',
        ),
        (_with_company(), '', '', ''),
    ],
    ids=[
        'whole line',
        'open-ended employee count',
        'no members, and a text after the line',
        'no industry',
        'no bullet',
        'no members segment',
        'two segments that are no count',
        'no line',
    ],
)
def test_the_company_line_is_told_apart_by_its_segments(
    raw: RawJobDetails, industry: str, employees: str, members: str
) -> None:
    job = parse_job_details(raw, NOW)
    assert (job.company_industry, job.company_employee_count, job.company_linkedin_members) == (
        industry,
        employees,
        members,
    )


def test_the_followers_keep_linkedins_wording() -> None:
    assert parse_job_details(FRESH, NOW).company_followers == '36,320 followers'
    raw: RawJobDetails = {**FRESH, 'company_texts': ['Lexroom', 'Follow']}
    assert parse_job_details(raw, NOW).company_followers == ''


@pytest.mark.parametrize(
    'text, description',
    [
        ('Every charm tells\na story.… more', 'Every charm tells\na story.'),
        ('Every charm tells a story.\n… more', 'Every charm tells a story.'),
        (
            'The computer use platform for enterprise workflows. ',
            'The computer use platform for enterprise workflows.',
        ),
        ('', ''),
    ],
    ids=['long bio', 'toggle on its own line', 'short bio without a toggle', 'no bio'],
)
def test_the_company_description_drops_the_expand_toggle(text: str, description: str) -> None:
    raw: RawJobDetails = {**FRESH, 'company_description_text': text}
    assert parse_job_details(raw, NOW).company_description == description


@pytest.mark.parametrize(
    'texts, benefits',
    [
        (
            [
                'About the job',
                'Benefits found in job post',
                'Commuter benefits, Disability insurance, Flexible Spending Account (FSA)',
            ],
            ['Commuter benefits', 'Disability insurance', 'Flexible Spending Account (FSA)'],
        ),
        (['About the job', 'Benefits found in job post', '401(k)'], ['401(k)']),
        (
            ['Benefits found in job post', ' Vision insurance,, 401(k), '],
            ['Vision insurance', '401(k)'],
        ),
        (['About the job', 'Benefits found in job post'], []),
        (['About the job', 'Vision insurance, 401(k)'], []),
        ([], []),
    ],
    ids=['several', 'one', 'empty items', 'heading alone', 'no heading', 'nothing'],
)
def test_the_benefits_of_the_job_post_follow_their_heading(
    texts: list[str], benefits: list[str]
) -> None:
    raw: RawJobDetails = {**FRESH, 'about_texts': texts}
    assert parse_job_details(raw, NOW).job_post_benefits == benefits


@pytest.mark.parametrize(
    'labels, verified',
    [
        (['Company logo for, Lexroom.', 'Verified job'], True),
        # The badges of the hiring team's profiles
        (['Company logo for, Lexroom.', 'Verified', 'Premium'], False),
        ([], False),
    ],
)
def test_only_the_job_marker_makes_a_panel_verified(labels: list[str], verified: bool) -> None:
    raw: RawJobDetails = {**FRESH, 'image_labels': labels}
    assert parse_job_details(raw, NOW).verified is verified


@pytest.mark.parametrize(
    'texts, reviewing',
    [
        ((TOP_LINE, 'Actively reviewing applicants', PREMIUM_TEXT), True),
        ((TOP_LINE, 'Promoted by hirer · Actively reviewing applicants'), True),
        ((TOP_LINE, 'No response insights available yet', PREMIUM_TEXT), False),
        ((TOP_LINE, PREMIUM_TEXT, 'Actively reviewing applicants'), False),
        ((TOP_LINE, 'Actively reviewing applicants for growth roles'), False),
    ],
    ids=['alone', 'after another segment', 'other status', 'later text', 'longer text'],
)
def test_the_status_line_says_applicants_are_reviewed(
    texts: tuple[str, ...], reviewing: bool
) -> None:
    assert parse_job_details(_with_top_texts(*texts), NOW).actively_reviewing is reviewing


# What the card and the panel can say of a job
PLAIN_CARD: RawJobRecord = {
    'job_id': '1',
    'card_texts': ['Registered Nurse\nRegistered Nurse', 'Biograph', 'San Mateo, CA (On-site)'],
    'card_labels': [],
    'card_img': '',
}
MARKED_CARD: RawJobRecord = {
    **PLAIN_CARD,
    'card_texts': [
        'Registered Nurse (Verified job)\nRegistered Nurse ',
        'Biograph',
        'San Mateo, CA (On-site)',
        'Actively reviewing applicants',
        'Be an early applicant',
        ' · ',
        'Promoted',
    ],
}
PLAIN_PANEL = _with_top_texts(TOP_LINE, 'No response insights available yet')
MARKED_PANEL: RawJobDetails = {
    **_with_top_texts(TOP_LINE, 'Promoted by hirer · Actively reviewing applicants'),
    'image_labels': ['Verified job'],
}


def _signals(data: EventData) -> tuple[bool, bool, bool | None, bool | None]:
    return (
        data.is_verified,
        data.is_promoted,
        data.is_actively_reviewing,
        data.is_early_applicant,
    )


@pytest.mark.parametrize(
    'card, panel, signals',
    [
        (MARKED_CARD, PLAIN_PANEL, (True, True, True, True)),
        (PLAIN_CARD, MARKED_PANEL, (True, True, True, False)),
        (PLAIN_CARD, PLAIN_PANEL, (False, False, False, False)),
        (MARKED_CARD, None, (True, True, True, True)),
        (PLAIN_CARD, None, (False, False, False, False)),
    ],
    ids=['card alone', 'panel alone', 'neither', 'marked card, no panel', 'plain card, no panel'],
)
def test_a_searched_job_has_the_signals_of_its_card_or_panel(
    card: RawJobRecord,
    panel: RawJobDetails | None,
    signals: tuple[bool, bool, bool, bool],
) -> None:
    details = parse_job_details(panel, NOW) if panel else None
    data = parse_job_record(card).event_data(query='', location='', job_index=0, details=details)
    assert _signals(data) == signals


@pytest.mark.parametrize(
    'panel, signals',
    [(MARKED_PANEL, (True, True, True, None)), (PLAIN_PANEL, (False, False, None, None))],
)
def test_a_single_job_leaves_unknown_what_its_page_does_not_say(
    panel: RawJobDetails, signals: tuple[bool, bool, bool | None, None]
) -> None:
    assert _signals(parse_job_details(panel, NOW).event_data()) == signals


def test_the_company_and_benefits_of_the_panel_reach_a_searched_job() -> None:
    details = parse_job_details(FRESH, NOW)
    data = parse_job_record(PLAIN_CARD).event_data('', '', 0, details)
    assert data.company_industry == 'Technology, Information and Internet'
    assert data.company_followers == '36,320 followers'
    assert data.company_linkedin_members == '330 on LinkedIn'
    assert data.company_description == 'Lexroom builds software for lawyers.'
    assert data.job_post_benefits == ['Commuter benefits', 'Disability insurance', '401(k)']
    # The card's own benefits stay apart from the posting's
    assert data.benefits == []


def test_each_record_has_its_own_list_of_benefits() -> None:
    details = parse_job_details(FRESH, NOW)
    assert details.event_data().job_post_benefits is not details.job_post_benefits

    card = parse_job_record(PLAIN_CARD)
    first, second = (card.event_data('', '', 0) for _ in range(2))
    assert first.job_post_benefits == []
    assert first.job_post_benefits is not second.job_post_benefits


ADA_LINK = 'https://www.linkedin.com/in/ada-example/'
ADA = HiringTeamMember(
    name='Ada Example',
    headline='Founding AI Engineer',
    profile_link=ADA_LINK,
    connection_degree='3rd+',
    role='Job poster',
)
ADA_TEXTS = ['Ada Example ', '• 3rd+', 'Founding AI Engineer', 'Job poster']


def _person(*texts: str, link: str = ADA_LINK) -> RawPerson:
    return {'texts': list(texts), 'link': link}


def _group(*members: RawPerson, heading: str = 'Meet the hiring team') -> RawPeopleGroup:
    return {'heading': heading, 'members': list(members)}


def _hiring_team(*groups: RawPeopleGroup) -> list[HiringTeamMember]:
    raw: RawJobDetails = {**FRESH, 'people_groups': list(groups)}
    return parse_job_details(raw, NOW).hiring_team


@pytest.mark.parametrize(
    'person, member',
    [
        (_person(*ADA_TEXTS), ADA),
        (_person(*ADA_TEXTS[:3], ''), ADA._replace(role='')),
        (_person(*ADA_TEXTS[:3]), ADA._replace(role='')),
        (_person(*ADA_TEXTS, link=''), ADA._replace(profile_link='')),
        (_person(*ADA_TEXTS, link=f'{ADA_LINK}?trackingId=INHU'), ADA),
        (_person('Ada Example', *ADA_TEXTS[2:]), ADA._replace(connection_degree='')),
        (_person('Ada Example', '1st', *ADA_TEXTS[2:]), ADA._replace(connection_degree='1st')),
        (_person('Ada Example', '• 3rd+', '', 'Job poster'), ADA._replace(headline='')),
        (_person('', *ADA_TEXTS[1:]), ADA._replace(name='')),
        (_person(*ADA_TEXTS[1:]), ADA._replace(name='')),
        (_person('Ada Example', 'Verified', *ADA_TEXTS[1:]), ADA),
        (_person('Ada Example', '• 3rd+', 'Premium', *ADA_TEXTS[2:]), ADA),
        (
            _person('Ada Example', '• 3rd+', 'Founding AI Engineer | Ex-Roblox | Ex-Yahoo', ''),
            ADA._replace(headline='Founding AI Engineer | Ex-Roblox | Ex-Yahoo', role=''),
        ),
        (_person('Ada Example'), HiringTeamMember(name='Ada Example', profile_link=ADA_LINK)),
    ],
    ids=[
        'full',
        'empty role',
        'no role',
        'no link',
        'tracked link',
        'no degree',
        'degree without a bullet',
        'empty headline',
        'empty name',
        'no name',
        'verified',
        'premium',
        'bars in the headline',
        'name alone',
    ],
)
def test_a_member_of_the_hiring_team(person: RawPerson, member: HiringTeamMember) -> None:
    assert _hiring_team(_group(person)) == [member]


def test_the_hiring_team_keeps_the_order_of_its_members() -> None:
    zoe = _person('Zoé Sample', '• 2nd', 'Recruiter', '', link='')

    assert _hiring_team(_group(_person(*ADA_TEXTS), zoe)) == [
        ADA,
        HiringTeamMember(name='Zoé Sample', headline='Recruiter', connection_degree='2nd'),
    ]


@pytest.mark.parametrize(
    'heading', ['People from your school', 'Meet the hiring team at Lexroom', 'Your connections']
)
def test_people_of_another_group_are_not_the_hiring_team(heading: str) -> None:
    other = _group(_person('Zoé Sample', '• 1st', 'Recruiter', ''), heading=heading)

    assert _hiring_team(other) == []
    assert _hiring_team(other, _group(_person(*ADA_TEXTS)), other) == [ADA]


def test_a_job_without_people_has_no_hiring_team() -> None:
    assert _hiring_team() == []
    assert _hiring_team(_group()) == []


def test_the_hiring_team_reaches_both_records_as_a_list_of_their_own() -> None:
    raw: RawJobDetails = {**FRESH, 'people_groups': [_group(_person(*ADA_TEXTS))]}
    details = parse_job_details(raw, NOW)
    card = parse_job_record(PLAIN_CARD)

    for data in (details.event_data(), card.event_data('', '', 0, details)):
        assert data.hiring_team == [ADA]
        assert data.hiring_team is not details.hiring_team

    first, second = (card.event_data('', '', 0) for _ in range(2))
    assert first.hiring_team == []
    assert first.hiring_team is not second.hiring_team


def test_every_field_of_the_panel_reaches_the_event_data() -> None:
    job = JobDetails(
        job_id='4438239210',
        title='Junior Software Engineer',
        company='Lexroom',
        place='Milan, Lombardy, Italy',
        company_img_link='https://media.licdn.com/lexroom.png',
        date_text='5 days ago',
        date='2026-11-18',
        reposted=True,
        applicant_count='94 people clicked apply',
        salary='€40K/yr - €50K/yr',
        insights=['Hybrid', 'Full-time'],
        is_easy_apply=True,
        apply_link='https://www.ycombinator.com/companies/lexroom/jobs/1',
        company_link='https://www.linkedin.com/company/lex-room/',
        company_employee_count='201-500 employees',
        description='Lexroom is building the AI platform.',
        description_html='<p>Lexroom is building the AI platform.</p>',
        company_industry='Software Development',
        company_followers='36,320 followers',
        company_linkedin_members='330 on LinkedIn',
        company_description='Lexroom builds software for lawyers.',
        job_post_benefits=['401(k)'],
        hiring_team=[ADA],
        verified=True,
        promoted=True,
        actively_reviewing=True,
    )

    assert job.event_data(query='engineer', location='Milan', job_index=3) == EventData(
        query='engineer',
        location='Milan',
        job_id='4438239210',
        job_index=3,
        link='https://www.linkedin.com/jobs/view/4438239210',
        title='Junior Software Engineer',
        company='Lexroom',
        place='Milan, Lombardy, Italy',
        company_img_link='https://media.licdn.com/lexroom.png',
        date_text='5 days ago',
        date='2026-11-18',
        reposted=True,
        applicant_count='94 people clicked apply',
        salary='€40K/yr - €50K/yr',
        insights=['Hybrid', 'Full-time'],
        is_easy_apply=True,
        apply_link='https://www.ycombinator.com/companies/lexroom/jobs/1',
        company_link='https://www.linkedin.com/company/lex-room/',
        company_employee_count='201-500 employees',
        description='Lexroom is building the AI platform.',
        description_html='<p>Lexroom is building the AI platform.</p>',
        is_verified=True,
        is_promoted=True,
        is_actively_reviewing=True,
        is_early_applicant=None,
        company_industry='Software Development',
        company_followers='36,320 followers',
        company_linkedin_members='330 on LinkedIn',
        company_description='Lexroom builds software for lawyers.',
        job_post_benefits=['401(k)'],
        hiring_team=[ADA],
    )
