"""Turn the raw pieces read off LinkedIn's job pages into EventData fields.

The in-page JavaScript only collects: ids, texts, hrefs and aria-labels, in document order.
Every decision about what those pieces mean is taken here, where it can be tested against
strings captured from the live page without a browser.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime
from typing import NamedTuple, TypedDict
from urllib.parse import parse_qs, urlsplit

from ..events import EventData, HiringTeamMember
from .constants import JOBS_URL
from .dates import parse_relative_date
from .text import clean_applicant_count, normalize_spaces


def _clean(text: str) -> str:
    return normalize_spaces(text).strip()


def _job_link(job_id: str) -> str:
    return f'{JOBS_URL}/view/{job_id}'


class RawJobRecord(TypedDict):
    """What the page script returns for one job card."""

    job_id: str
    # innerText of every <p> of the card, in document order: title, company, place, then
    # the optional salary, tag and benefits pills and the footer items ("Viewed", " · ",
    # "Easy Apply", "Promoted")
    card_texts: list[str]
    # aria-label of every button of the card ("More options", "Dismiss <title> job")
    card_labels: list[str]
    card_img: str


class RawAnchor(TypedDict):
    text: str
    href: str
    # aria-label, '' when absent
    label: str


class RawPerson(TypedDict):
    # innerText of every <p> of the person's card, in document order, the empty ones included:
    # name, connection degree ("• 3rd+"), headline, then the role
    texts: list[str]
    # href of the profile, '' when absent
    link: str


class RawPeopleGroup(TypedDict):
    # "Meet the hiring team"
    heading: str
    members: list[RawPerson]


class RawJobDetails(TypedDict):
    """What the page script returns for the detail components of one job, the same on the
    search-results panel and on the single job page. Nothing said to be above the "About the job"
    component comes from the slot of the people one can reach out to."""

    job_id: str
    # innerText of every <p> above the "About the job" component, in document order: company,
    # title, the top line ("<place> · <date> · <applicants>"), the optional status line
    # ("Promoted by hirer · Responses managed off LinkedIn"), then whatever follows
    top_texts: list[str]
    # Every anchor above the "About the job" component, in document order
    anchors: list[RawAnchor]
    # aria-label of every button above the "About the job" component
    button_labels: list[str]
    # aria-label of every role="img" element above the "About the job" component: the company's
    # logo, the job's "Verified job" marker
    image_labels: list[str]
    company_img: str
    # innerText and innerHTML of the posting's text box in the "About the job" component, its
    # expand toggle included; of the whole component, heading included, when it has no box
    description_text: str
    description_html: str
    # Texts of the headings and paragraphs of the "About the job" component outside its text box
    about_texts: list[str]
    # Leaf texts of the "About the company" component, its text box left out
    company_texts: list[str]
    # innerText of the company's text box, its expand toggle included; '' when it has no box
    company_description_text: str
    # Whether the slot of the people one can reach out to was filled, or left empty; False while
    # it loads or is absent
    people_settled: bool
    people_groups: list[RawPeopleGroup]


class JobDetails(NamedTuple):
    job_id: str
    title: str
    company: str
    place: str
    company_img_link: str
    date_text: str
    date: str
    reposted: bool
    applicant_count: str
    salary: str
    insights: list[str]
    is_easy_apply: bool
    # The decoded off-site target of an external apply anchor; '' for Easy Apply and for an
    # external apply control that is a button with no href
    apply_link: str
    company_link: str
    company_employee_count: str
    company_industry: str
    company_followers: str
    company_linkedin_members: str
    company_description: str
    description: str
    description_html: str
    job_post_benefits: list[str]
    hiring_team: list[HiringTeamMember]
    verified: bool
    promoted: bool
    actively_reviewing: bool

    def event_data(self, query: str = '', location: str = '', job_index: int = -1) -> EventData:
        return EventData(
            query=query,
            location=location,
            job_id=self.job_id,
            job_index=job_index,
            link=_job_link(self.job_id),
            apply_link=self.apply_link,
            title=self.title,
            company=self.company,
            company_link=self.company_link,
            company_employee_count=self.company_employee_count,
            company_img_link=self.company_img_link,
            place=self.place,
            description=self.description,
            description_html=self.description_html,
            date=self.date,
            date_text=self.date_text,
            insights=self.insights,
            salary=self.salary,
            is_easy_apply=self.is_easy_apply,
            applicant_count=self.applicant_count,
            reposted=self.reposted,
            is_verified=self.verified,
            is_promoted=self.promoted,
            # The panel shows some other status in its place, so its absence says nothing, and
            # it never says whether an applicant would be early
            is_actively_reviewing=True if self.actively_reviewing else None,
            is_early_applicant=None,
            company_industry=self.company_industry,
            company_followers=self.company_followers,
            company_linkedin_members=self.company_linkedin_members,
            company_description=self.company_description,
            job_post_benefits=list(self.job_post_benefits),
            hiring_team=list(self.hiring_team),
        )


class JobRecord(NamedTuple):
    job_id: str
    title: str
    company: str
    place: str
    company_img_link: str
    link: str
    verified: bool
    promoted: bool
    actively_reviewing: bool
    early_applicant: bool
    benefits: list[str]

    def event_data(
        self, query: str, location: str, job_index: int, details: JobDetails | None = None
    ) -> EventData:
        # The card's own fields win over the panel's, which shows the same job differently
        # ("Milan, Lombardy, Italy" on the panel against "Milan (Hybrid)" on the card)
        base = details.event_data() if details else EventData()
        return base._replace(
            query=query,
            location=location,
            job_id=self.job_id,
            job_index=job_index,
            link=self.link,
            title=self.title or base.title,
            company=self.company or base.company,
            company_img_link=self.company_img_link or base.company_img_link,
            place=self.place or base.place,
            benefits=self.benefits,
            is_verified=self.verified or base.is_verified,
            is_promoted=self.promoted or base.is_promoted,
            is_actively_reviewing=self.actively_reviewing or bool(base.is_actively_reviewing),
            is_early_applicant=self.early_applicant,
            job_post_benefits=list(base.job_post_benefits),
            hiring_team=list(base.hiring_team),
        )


class ResultsTotal(NamedTuple):
    # None when the page shows no count; a lower bound when capped ("99+ results")
    total: int | None
    capped: bool


# The card's dismiss button names the job: "Dismiss <title> job"
_DISMISS_LABEL = re.compile(r'^Dismiss (?P<title>.+) job$')

# The markers of a sponsored posting, each a whole segment: a footer item of the card or a
# segment of the panel's status line
_PROMOTED_MARKERS = frozenset({'Promoted', 'Promoted by hirer'})

# The verified marker: a suffix of the card title's screen reader line, and an image of the panel.
# "Verified" alone is the badge of a member's profile.
_VERIFIED_SUFFIX = '(Verified job)'
_VERIFIED_LABEL = 'Verified job'

# Each a whole footer item of the card; the first is a segment of the panel's status line too
_ACTIVELY_REVIEWING = 'Actively reviewing applicants'
_EARLY_APPLICANT = 'Be an early applicant'

# The card's benefits pill lists benefit names, optionally followed by a remainder
# ("Medical, Vision, Dental, 401(k), +1 benefit"), or holds only a count ("9 benefits"). A
# list shown without the trailing word is told apart from the card's other pills by its names.
_BENEFITS_SUFFIX = re.compile(r'\s*\bbenefits?$', re.IGNORECASE)
_BENEFITS_REMAINDER = re.compile(r'^\+?\d+$')
_BENEFIT_NAMES = frozenset(
    {
        'Medical',
        'Vision',
        'Dental',
        '401(k)',
        'Pension plan',
        'Paid maternity leave',
        'Paid paternity leave',
        'Commuter benefits',
        'Student loan assistance',
        'Tuition assistance',
        'Disability insurance',
        'Child care support',
    }
)

_RESULTS_TOTAL = re.compile(r'^(?P<count>[\d,]+)(?P<plus>\+?) results?$')

# The date segment of the top line is recognised by its shape, never by its position, since
# any segment of that line may be absent
_DATE_SEGMENT = re.compile(r'\bago\b|\bjust now\b', re.IGNORECASE)

_REPOSTED = re.compile(r'^Reposted\b', re.IGNORECASE)

# A pay range carries a period ("30K EUR/yr - 50K EUR/yr", "$100K/yr - $150K/yr")
_SALARY = re.compile(r'\d.*/(?:yr|mo|wk|day|hr)\b')

_EASY_APPLY_LABEL = re.compile(r'^Easy Apply\b')
_EXTERNAL_APPLY_LABEL = 'Apply on company website'

# LinkedIn routes every off-site link through this redirect, the target in its `url` param
_SAFETY_REDIRECT_PATH = '/safety/go/'

_COMPANY_PATH = re.compile(r'^/company/[^/]+/')
_EMPLOYEE_COUNT = re.compile(r'\bemployees?$')
_LINKEDIN_MEMBERS = re.compile(r'^\d\S* on LinkedIn$')
_FOLLOWERS = re.compile(r'^\d\S* followers?$')
# Joins the industry, the employee count and the members on LinkedIn into the company's line
_COMPANY_LINE_BULLET = '•'

_BENEFITS_HEADING = 'Benefits found in job post'

_HIRING_TEAM_HEADING = 'Meet the hiring team'
_CONNECTION_DEGREE = re.compile(r'^•?\s*(?P<degree>(?:1st|2nd|3rd)\+?)$')
# The badges of a profile, neither its headline nor its role
_PROFILE_BADGES = frozenset({'Verified', 'Premium'})

# Neither the component's own heading nor the text box's expand toggle is part of the posting
_ABOUT_HEADING_TEXT = re.compile(r'^\s*About the job\s*')
_ABOUT_HEADING_HTML = re.compile(r'<h2\b[^>]*>\s*About the job\s*</h2>')
_EXPAND_TOGGLE_TEXT = re.compile(r'\s*…\s*more\s*$')
_EXPAND_TOGGLE_HTML = re.compile(r'<button\b[^>]*>.*?</button>', re.DOTALL)


def _title(raw: RawJobRecord) -> str:
    for label in raw['card_labels']:
        match = _DISMISS_LABEL.match(label.strip())
        if match:
            return _clean(match['title'])

    # The title paragraph holds a screen reader line, which may carry a "(Verified job)"
    # suffix, followed by the visible title
    if not raw['card_texts']:
        return ''
    lines = [line for line in raw['card_texts'][0].split('\n') if line.strip()]
    return _clean(lines[-1]) if lines else ''


def _benefits(texts: list[str]) -> list[str]:
    for text in texts:
        has_suffix = bool(_BENEFITS_SUFFIX.search(text))
        items = [item.strip() for item in _BENEFITS_SUFFIX.sub('', text).split(',')]
        names = [item for item in items if item and not _BENEFITS_REMAINDER.match(item)]
        if has_suffix or (names and all(name in _BENEFIT_NAMES for name in names)):
            return names
    return []


def _is_promoted(segments: list[str]) -> bool:
    return not _PROMOTED_MARKERS.isdisjoint(segments)


def parse_job_record(raw: RawJobRecord) -> JobRecord:
    texts = [_clean(text) for text in raw['card_texts']]
    job_id = raw['job_id']

    return JobRecord(
        job_id=job_id,
        title=_title(raw),
        company=texts[1] if len(texts) > 1 else '',
        place=texts[2] if len(texts) > 2 else '',
        company_img_link=raw['card_img'],
        link=_job_link(job_id),
        verified=bool(texts) and _VERIFIED_SUFFIX in texts[0],
        promoted=_is_promoted(texts[3:]),
        actively_reviewing=_ACTIVELY_REVIEWING in texts[3:],
        early_applicant=_EARLY_APPLICANT in texts[3:],
        benefits=_benefits(texts[3:]),
    )


def _split_segments(text: str) -> list[str]:
    return [segment for segment in (_clean(part) for part in text.split('·')) if segment]


def _top_and_status_lines(texts: list[str]) -> tuple[list[str], list[str]]:
    """The segments of the top line and of the first non-blank text after it, [] when absent"""
    for index, text in enumerate(texts):
        segments = _split_segments(text)
        if any(
            _DATE_SEGMENT.search(segment) or clean_applicant_count(segment) for segment in segments
        ):
            status_line = next((following for following in texts[index + 1 :] if following), '')
            return segments, _split_segments(status_line)
    return [], []


def _is_bare_origin(href: str) -> bool:
    parts = urlsplit(href)
    return (
        parts.netloc == 'www.linkedin.com'
        and parts.path in ('', '/')
        and not parts.query
        and not parts.fragment
    )


def _is_pill(anchor: RawAnchor, job_id: str, title: str) -> bool:
    # A pill links to the search results with its job selected, to the job's own page, or, on the
    # single job page, to LinkedIn's bare origin. The title can link there too, and a navigation
    # link to the bare origin is told apart by its aria-label.
    href = anchor['href']
    text = _clean(anchor['text'])
    points_at_job = f'currentJobId={job_id}' in href or f'/jobs/view/{job_id}/' in href
    is_pill_link = points_at_job or (_is_bare_origin(href) and not anchor['label'])
    return is_pill_link and bool(text) and text != title


def decode_safety_redirect(href: str) -> str:
    """The target of a LinkedIn /safety/go/ redirect, '' for any other url"""
    parts = urlsplit(href)
    if parts.path != _SAFETY_REDIRECT_PATH:
        return ''
    return parse_qs(parts.query).get('url', [''])[0]


def _new_tab_urls(node: object) -> Iterator[str]:
    """The url of every node of a tree marked openInNewTab with a urlValue, in document order"""
    if isinstance(node, list):
        for item in node:
            yield from _new_tab_urls(item)
    elif isinstance(node, dict):
        url_value = node.get('urlValue')
        if node.get('openInNewTab') is True and isinstance(url_value, dict):
            url = url_value.get('url')
            if isinstance(url, str):
                yield url
        for value in node.values():
            yield from _new_tab_urls(value)


def parse_navigation_apply_link(body: str) -> str:
    """
    The off-site target of the apply link in the answer to a server-action apply button

    The answer is a React Flight stream, one `<id>:<payload>` chunk per line. Some payloads are
    JSON trees holding the actions of the screen the button opens; among them, the one that opens
    a new tab on a /safety/go/ redirect carries the apply site. Every other url, the member's own
    profile or a LinkedIn settings page, is not a redirect off LinkedIn and is skipped.

    :param body: str the raw response text
    :return: str the decoded target, '' when the answer holds none
    """

    for line in body.splitlines():
        _id, colon, payload = line.partition(':')
        if not colon:
            continue
        try:
            tree: object = json.loads(payload)
        except ValueError:
            # A module reference such as I["$1",[],"Screen"], or a line cut short
            continue
        for url in _new_tab_urls(tree):
            target = decode_safety_redirect(url)
            if target:
                return target
    return ''


def _apply_link(anchors: list[RawAnchor]) -> str:
    for anchor in anchors:
        if anchor['label'] == _EXTERNAL_APPLY_LABEL:
            target = decode_safety_redirect(anchor['href'])
            if target:
                return target
    return ''


def _company_link(anchors: list[RawAnchor]) -> str:
    for anchor in anchors:
        parts = urlsplit(anchor['href'])
        if _COMPANY_PATH.match(parts.path):
            return f'{parts.scheme}://{parts.netloc}{parts.path}'
    return ''


def _company_line(texts: list[str]) -> list[str]:
    """The segments of the first run of texts joined by bullets, [] when there is none"""
    if _COMPANY_LINE_BULLET not in texts:
        return []
    bullet = texts.index(_COMPANY_LINE_BULLET)
    segments = texts[max(bullet - 1, 0) : bullet]
    while texts[bullet : bullet + 1] == [_COMPANY_LINE_BULLET]:
        segments += texts[bullet + 1 : bullet + 2]
        bullet += 2
    return segments


def _company_industry(texts: list[str]) -> str:
    # The segment of the line that is neither of its counts; more than one names no industry
    others = [
        segment
        for segment in _company_line(texts)
        if not _EMPLOYEE_COUNT.search(segment) and not _LINKEDIN_MEMBERS.match(segment)
    ]
    return others[0] if len(others) == 1 else ''


def _job_post_benefits(texts: list[str]) -> list[str]:
    if _BENEFITS_HEADING not in texts:
        return []
    following = texts[texts.index(_BENEFITS_HEADING) + 1 :]
    return [item for item in map(_clean, following[0].split(',')) if item] if following else []


def _hiring_team_member(person: RawPerson) -> HiringTeamMember:
    # The degree has a shape of its own; the headline and the role are told apart by position,
    # so the empty texts between them count
    texts = [text for text in map(_clean, person['texts']) if text not in _PROFILE_BADGES]
    has_name = bool(texts) and not _CONNECTION_DEGREE.match(texts[0])
    name = texts.pop(0) if has_name else ''
    degree = _CONNECTION_DEGREE.match(texts[0]) if texts else None
    headline, role, *_ = [*texts[1 if degree else 0 :], '', '']
    link = urlsplit(person['link'])
    return HiringTeamMember(
        name=name,
        headline=headline,
        profile_link=f'{link.scheme}://{link.netloc}{link.path}' if person['link'] else '',
        connection_degree=degree['degree'] if degree else '',
        role=role,
    )


def _hiring_team(groups: list[RawPeopleGroup]) -> list[HiringTeamMember]:
    return [
        _hiring_team_member(person)
        for group in groups
        if _clean(group['heading']) == _HIRING_TEAM_HEADING
        for person in group['members']
    ]


def parse_job_details(raw: RawJobDetails, now: datetime) -> JobDetails:
    job_id = raw['job_id']
    texts = [_clean(text) for text in raw['top_texts']]
    title = texts[1] if len(texts) > 1 else ''

    segments, status_segments = _top_and_status_lines(texts)
    date_text = next((segment for segment in segments if _DATE_SEGMENT.search(segment)), '')
    applicant_count = next(
        (count for count in (clean_applicant_count(segment) for segment in segments) if count), ''
    )
    place = segments[0] if segments and segments[0] not in (date_text, applicant_count) else ''

    pills = [_clean(anchor['text']) for anchor in raw['anchors'] if _is_pill(anchor, job_id, title)]
    salary = next((text for text in pills if _SALARY.search(text)), '')
    labels = raw['button_labels'] + [anchor['label'] for anchor in raw['anchors']]
    company_texts = [text for text in map(_clean, raw['company_texts']) if text]

    return JobDetails(
        job_id=job_id,
        title=title,
        company=texts[0] if texts else '',
        place=place,
        company_img_link=raw['company_img'],
        date_text=date_text,
        date=parse_relative_date(date_text, now),
        reposted=bool(_REPOSTED.match(date_text)),
        applicant_count=applicant_count,
        salary=salary,
        insights=[text for text in pills if text != salary],
        is_easy_apply=any(_EASY_APPLY_LABEL.match(label) for label in labels),
        apply_link=_apply_link(raw['anchors']),
        company_link=_company_link(raw['anchors']),
        company_employee_count=next(
            (text for text in company_texts if _EMPLOYEE_COUNT.search(text)), ''
        ),
        company_industry=_company_industry(company_texts),
        company_followers=next((text for text in company_texts if _FOLLOWERS.match(text)), ''),
        company_linkedin_members=next(
            (text for text in company_texts if _LINKEDIN_MEMBERS.match(text)), ''
        ),
        company_description=_EXPAND_TOGGLE_TEXT.sub('', raw['company_description_text']).strip(),
        description=_EXPAND_TOGGLE_TEXT.sub(
            '', _ABOUT_HEADING_TEXT.sub('', raw['description_text'])
        ).strip(),
        description_html=_EXPAND_TOGGLE_HTML.sub(
            '', _ABOUT_HEADING_HTML.sub('', raw['description_html'], count=1)
        ).strip(),
        job_post_benefits=_job_post_benefits([_clean(text) for text in raw['about_texts']]),
        hiring_team=_hiring_team(raw['people_groups']),
        verified=_VERIFIED_LABEL in raw['image_labels'],
        promoted=_is_promoted(status_segments),
        actively_reviewing=_ACTIVELY_REVIEWING in status_segments,
    )


def parse_results_total(text: str) -> ResultsTotal:
    match = _RESULTS_TOTAL.match(_clean(text))
    if not match:
        return ResultsTotal(total=None, capped=False)
    return ResultsTotal(total=int(match['count'].replace(',', '')), capped=bool(match['plus']))
