"""Pages shaped as LinkedIn's, holding the strings the unit tests captured live."""

from __future__ import annotations

import json
from html import escape
from typing import NamedTuple
from urllib.parse import urlencode

from linkedin_jobs_scraper.utils.job_record import RawJobDetails, RawJobRecord
from tests.post_ids import snowflake, token
from tests.unit.test_apply_link import CAPTURED_APPLY_SITE, CAPTURED_NAVIGATION
from tests.unit.test_job_details import (
    FRESH,
    ORIGIN_HREF,
    PILL_HREF,
    REPOSTED,
    SAFETY_HREF,
    details,
)
from tests.unit.test_job_record import EASY_APPLY_PROMOTED, ORGANIC, VERIFIED_PROMOTED


def head(lang: str = 'en') -> str:
    # Without an icon of its own a page makes Chrome ask for /favicon.ico
    return (
        f'<!doctype html><html lang="{lang}"><meta charset="utf-8"><link rel="icon" href="data:,">'
    )


HEAD = head()

# The signed in navigation: a test id, a component key, and links only a member has
NAVIGATION = (
    '<header><div data-testid="primary-nav"><div componentkey="primaryNavLinksComponentRef">'
    '<nav><ul><li><button aria-label="Home, 1 new notification">Home</button></li>'
    '<li><a href="/mynetwork" aria-label="My Network, 0 new notifications">My Network</a></li>'
    '<li><a href="/jobs/" aria-label="Jobs, 0 new notifications">Jobs</a></li>'
    '<li><a href="/messaging/" aria-label="Messaging, 0 new notifications">Messaging</a></li>'
    '<li><a href="/notifications/" aria-label="Notifications, 19 new notifications">'
    'Notifications</a></li></ul></nav></div></div></header>'
)

HOME = f'{HEAD}{NAVIGATION}<main><p>Start a post</p></main>'

# The logged out pages, captured on an Italian connection: the home page and the sign in page
# are server-driven screens without a form or a stable class, the jobs search is the legacy one
HOME_TEXT = 'Ti diamo il benvenuto nella tua community professionale'
GUEST_HOME = (
    f'{head("it")}<div data-sdui-screen="com.linkedin.sdui.flagshipnav.guestexperiences.GuestHome">'
    '<nav><a href="/"></a><a href="/top-content">Contenuti principali</a>'
    '<a href="https://www.linkedin.com/jobs/search">Lavoro</a>'
    '<a href="https://www.linkedin.com/signup?trk=guest_homepage-basic_nav-header-join">'
    'Iscriviti ora</a>'
    '<a href="https://www.linkedin.com/login/it?trk=guest_homepage-basic_nav-header-signin">'
    f'Accedi</a></nav><main id="workspace"><h1>{HOME_TEXT}</h1>'
    '<button>Accedi con l\u2019email</button></main></div>'
)
SIGN_IN = (
    f'{head("it")}<div data-sdui-screen="com.linkedin.sdui.flagshipnav.login.Login">'
    '<main id="workspace"><div data-testid="lazy-column"><h1>Accedi</h1>'
    '<a href="/signup/cold-join/?fromLogin=true">Iscriviti ora</a>'
    '<input type="email" id="_R_e3ppriejj35656j6_" autocomplete="username webauthn">'
    '<input type="password" id="_R_1lppriejj35656j6_" autocomplete="current-password">'
    '<a href="/passwordReset/">Hai dimenticato la password?</a></div></main></div>'
)
SIGNED_OUT = (
    f'{head("it")}<header><nav>'
    '<a href="/?trk=public_jobs_nav-header-logo">LinkedIn</a>'
    '<a href="https://www.linkedin.com/signup/cold-join?source=jobs_registration'
    '&trk=public_jobs_nav-header-join">Iscriviti ora</a>'
    '<a href="https://www.linkedin.com/login?fromSignIn=true'
    '&trk=public_jobs_nav-header-signin">Accedi</a></nav></header>'
    '<main id="main-content" role="main"><form role="search" action="/jobs/search">'
    '<input name="keywords"></form><p>11.000+ offerte di lavoro</p>'
    '<form data-id="sign-in-form" action="https://www.linkedin.com/uas/login-submit" '
    'method="post" hidden><input type="hidden" name="loginCsrfParam"></form></main>'
)


def _without_marker(job: RawJobDetails) -> RawJobDetails:
    """The details of a job whose status line does not say it is promoted"""
    texts = [text.replace('Promoted by hirer · ', '') for text in job['top_texts']]
    return {**job, 'top_texts': texts}


JOBS: dict[str, RawJobDetails] = {
    '4438239210': {
        **REPOSTED,
        'anchors': [
            *REPOSTED['anchors'],
            {'text': 'Apply', 'href': SAFETY_HREF, 'label': 'Apply on company website'},
        ],
        'button_labels': ['More options', 'Save the job'],
    },
    '4492629290': {
        **FRESH,
        'button_labels': ['More options', 'Easy Apply to this job', 'Save the job'],
    },
    '4493630969': _without_marker(
        details('4493630969', 'Italy · 1 year ago · Over 100 people clicked apply')
    ),
}

# Jobs whose apply control is a server-action button: a click asks NAVIGATION_PATH where to go
# and opens a modal, not a tab
SERVER_ACTION_JOBS = ['4479328784', '4479328785']
for _job_id in SERVER_ACTION_JOBS:
    JOBS[_job_id] = {
        **details(_job_id, 'Italy · 1 week ago · 12 applicants'),
        'button_labels': ['More options', 'Apply on company website', 'Save the job'],
    }

NAVIGATION_PATH = '/flagship-web/rsc-action/actions/navigation'


def apply_site(job_id: str) -> str:
    """The site the apply button of a server-action job leads to."""
    return CAPTURED_APPLY_SITE.replace('00000000-0000-0000-0000-000000000000', job_id)


def navigation_answer(job_id: str) -> str:
    """The answer to the navigation request of a server-action job's apply button."""
    return CAPTURED_NAVIGATION.replace('00000000-0000-0000-0000-000000000000', job_id)


def _organic(job_id: str) -> RawJobRecord:
    return {**ORGANIC, 'job_id': job_id}


# A full page of results
CARDS: list[RawJobRecord] = [
    # Without its dismiss label, its title is the visible line of its first paragraph
    {**VERIFIED_PROMOTED, 'card_labels': ['More options']},
    EASY_APPLY_PROMOTED,
    ORGANIC,
    *(_organic(str(4500000000 + index)) for index in range(22)),
]

# The same page, with no card saying its job is promoted
UNMARKED_CARDS: list[RawJobRecord] = [
    {**card, 'card_texts': [text for text in card['card_texts'] if text != 'Promoted']}
    for card in CARDS
]

DETAILS_PATH = '/fake/details/'


def _paragraphs(texts: list[str]) -> str:
    return ''.join('<p>' + escape(text).replace('\n', '<br>') + '</p>' for text in texts)


def _buttons(labels: list[str]) -> str:
    return ''.join(f'<button aria-label="{escape(label)}"></button>' for label in labels)


def _image(src: str) -> str:
    return f'<img src="{escape(src)}">' if src else ''


JOB_CARD_KEY_PREFIX = 'job-card-component-ref-'


def _cards(cards: list[RawJobRecord], key_prefix: str) -> str:
    html = ''
    for card in cards:
        key = f'{key_prefix}{card["job_id"]}'
        html += (
            f'<div role="button" componentkey="{key}"><div componentkey="{key}">'
            f'{_image(card["card_img"])}{_paragraphs(card["card_texts"])}'
            f'{_buttons(card["card_labels"])}</div></div>'
        )
    return html


COMPANY_HREF = 'https://www.linkedin.com/company/lex-room/life/'
COMPANY_BIO = 'Lexroom builds software for lawyers.'
COMPANY_KEY = 'JobDetails_AboutTheCompany_{}'

# The expand toggle of a text box
EXPAND_TOGGLE = (
    '<button data-testid="expandable-text-button"><span><span><span>…</span><span> more</span>'
    '</span></span></button>'
)

# The jobs LinkedIn suggests under the one on its own page: other jobs' markers, and a link to
# another company
MORE_JOBS = """
    <div componentkey="JobDetailsSimilarJobsSlot_{}"><div>
        <h2>More jobs</h2>
        <a href="https://www.linkedin.com/company/other-co/life/">Other Co</a>
        <p>Data Engineer (Verified job)<br>Data Engineer
            <span role="img" aria-label="Verified job"></span></p>
        <p>Other Co</p><p>Rome (Hybrid)</p><p>Actively reviewing applicants</p>
        <p>Posted 1 week ago</p><p> · </p><p>Be an early applicant</p><p> · </p><p>Promoted</p>
        <p>Benefits found in job post</p><p>Pension plan</p>
        <p>9 followers</p><p>Banking</p><p> • </p><p>1 employee</p><p> • </p><p>1 on LinkedIn</p>
    </div></div>
"""


def _spans(texts: list[str]) -> str:
    return ''.join(f'<p><span>{escape(text)}</span></p>' for text in texts)


def _image_labels(labels: list[str]) -> str:
    return ''.join(f'<span role="img" aria-label="{escape(label)}"></span>' for label in labels)


PEOPLE_KEY = 'JobDetailsPeopleWhoCanHelpSlot_{}'

# The slot of the people one can reach out to before its contents arrive: nested boxes, no text
PEOPLE_SKELETON = '<div><div><div></div><div><div></div><div></div></div></div></div>'


class PeopleSlot(NamedTuple):
    """The slot of the people one can reach out to, None when the page has none"""

    contents: str | None = ''
    # What takes the place of its contents once every other component has arrived; None leaves
    # them as they are
    later: str | None = None


NO_PEOPLE = PeopleSlot()


def person(
    name: str,
    headline: str,
    slug: str = '',
    degree: str = '• 3rd+',
    role: str = '',
    badge: str = 'Verified',
) -> str:
    """The card of a person, whose name and texts lie in no link without a slug. No role and no
    card without a link was seen live: where they stand is an assumption."""
    tag = f'a href="https://www.linkedin.com/in/{slug}/"' if slug else 'div'
    degree_text = f'<p>{escape(degree)}</p>' if degree else ''
    return f"""
        <div>
            <{tag}>
                <figure aria-hidden="true"><svg></svg><img alt="" src="data:,{slug}"></figure>
                <div>
                    <p><span>{escape(name)}<span role="img" aria-label="{badge}"></span></span></p>
                    {degree_text}
                    <div><p><span>{escape(headline)}</span></p></div>
                    <p>{escape(role)}</p>
                </div>
            </{tag.split(maxsplit=1)[0]}>
            <div><a href="/messaging/compose/?profileUrn=1" aria-label="Message">Message</a></div>
        </div>
    """


def people_group(*people: str, heading: str = 'Meet the hiring team') -> str:
    return f'<div><p>{escape(heading)}</p>{"".join(people)}</div>'


def people(*groups: str) -> str:
    """What fills the slot. The last group ends in a link to all of its people. One group of one
    person is all that was seen live: how several are laid out is an assumption."""
    show_all = '<hr role="presentation"><a href="/jobs/search-results/?currentJobId=1">Show all</a>'
    inner = ''.join(groups).removesuffix('</div>') + f'{show_all}</div>'
    return f'<div><div><div><h2>People you can reach out to</h2>{inner}</div></div></div>'


def _people_slot(job_id: str, slot: PeopleSlot) -> str:
    if slot.contents is None:
        return ''
    key = PEOPLE_KEY.format(job_id)
    later = '' if slot.later is None else f' data-later="{escape(slot.later)}"'
    return f'<div id="{key}" componentkey="{key}"{later}>{slot.contents}</div>'


def job_details(job_id: str, more_jobs: str = '', people_slot: PeopleSlot = NO_PEOPLE) -> str:
    """The column of a job's details, then the components of more_jobs. The "About the job"
    component is keyed by an id unrelated to the job's."""
    job = JOBS[job_id]
    anchors = ''.join(
        f'<a href="{escape(anchor["href"])}" aria-label="{escape(anchor["label"])}">'
        f'{escape(anchor["text"])}</a>'
        for anchor in job['anchors']
    )
    posting = job['description_html'].replace('<h2 class="cfsjq5">About the job</h2>', '')
    # The company's name and followers are its link, the rest of its line follows
    name, rest = job['company_texts'][:2], job['company_texts'][2:]
    bio = (
        f'<p><span data-testid="expandable-text-box">{COMPANY_BIO}{EXPAND_TOGGLE}</span></p>'
        if job['company_description_text']
        else ''
    )
    # The heading of the section is part of its texts
    about = _paragraphs(job['about_texts'][1:])
    return f"""
        <div data-testid="lazy-column">
            {_image(job['company_img'])}{_paragraphs(job['top_texts'])}{anchors}
            {_image_labels(job['image_labels'])}{_buttons(job['button_labels'])}
            {_people_slot(job_id, people_slot)}
            <div componentkey="934fb97d-ca4a-4f88-9665-aaf07fc70913">
                <h2>About the job</h2>
                <div data-testid="expandable-text-box">{posting}<button>… more</button></div>
                <hr>{about}
            </div>
            <div componentkey="{COMPANY_KEY.format(job_id)}">
                <div><div><h2>About the company</h2></div><div>
                    <div><a href="{COMPANY_HREF}"><img src="data:,">{_spans(name)}</a></div>
                    <div>{_spans(rest)}</div>{bio}
                </div></div>
            </div>
            {more_jobs}
        </div>
    """


# A server-action apply button asks LinkedIn where to go, then opens a modal whose Continue
# would open the site. The modal closes on Escape, as a <dialog> opened with showModal() does.
SERVER_ACTION_APPLY = f"""
    document.addEventListener('click', async event => {{
        const button = event.target.closest('button[aria-label="Apply on company website"]');
        if (!button) {{
            return;
        }}
        const link = document.querySelector('a[href*="/jobs/view/"]');
        const match = link && link.getAttribute('href').match(/\\/jobs\\/view\\/(\\d+)/);
        const jobId = match ? match[1] : '';
        const response = await fetch(
            '{NAVIGATION_PATH}?screenId=com.linkedin.sdui.flagshipnav.jobs.ShareYourProfileModal',
            {{method: 'POST', body: JSON.stringify({{jobId}})}},
        );
        await response.text();
        setTimeout(() => {{
            const dialog = document.createElement('dialog');
            dialog.innerHTML = '<p>Share your profile?</p><button>Continue</button>';
            document.body.append(dialog);
            dialog.showModal();
        }}, 200);
    }});
"""

# The components of a job arrive empty and fill in one after the other: in the order of the
# page, or the last one first, as the company's section can on the single job page. The people
# slot is there from the start, and changes well after them.
STREAM_DETAILS = """
    function streamDetails(root, lastFirst) {
        const components = root.querySelectorAll(
            '[data-testid="lazy-column"] > [componentkey]:not([id^="JobDetailsPeople"])');
        components.forEach((component, index) => {
            const contents = [...component.childNodes];
            const turn = lastFirst ? components.length - index : index + 1;
            component.replaceChildren();
            setTimeout(() => component.append(...contents), 150 * turn);
        });
        const people = root.querySelector('[data-later]');
        if (people) {
            const later = people.dataset.later;
            people.removeAttribute('data-later');
            setTimeout(() => { people.innerHTML = later; }, 150 * components.length + 1000);
        }
    }
"""


def single_job(job_id: str, people_slot: PeopleSlot = NO_PEOPLE) -> str:
    if job_id not in JOBS:
        return (
            f'{HEAD}{NAVIGATION}<main><p>Unable to load the page</p><p>Job id provided may not be '
            'valid or the job posting has been removed.</p></main>'
        )
    # The pills link to the job selected on the search panel, to the bare origin here
    job = job_details(job_id, MORE_JOBS.format(job_id), people_slot).replace(
        f'href="{escape(PILL_HREF.format(job_id))}"', f'href="{ORIGIN_HREF}"'
    )
    return (
        f'{HEAD}{NAVIGATION}<main>{job}</main>'
        f'<script>{STREAM_DETAILS}{SERVER_ACTION_APPLY} '
        'streamDetails(document.querySelector("main"), true);</script>'
    )


# A card shows its details once opened, and asks for them again when refused
OPEN_CARDS = f"""
    async function openDetails(jobId) {{
        const response = await fetch('{DETAILS_PATH}' + jobId);
        if (!response.ok) {{
            setTimeout(() => openDetails(jobId), 300);
            return;
        }}
        const panel = document.querySelector('main');
        panel.innerHTML = await response.text();
        streamDetails(panel, false);
    }}
    document.addEventListener('click', event => {{
        const card = event.target.closest('[componentkey^="job-card-component-ref-"]');
        if (card) {{
            openDetails(card.getAttribute('componentkey').replace(/[^0-9]/g, ''));
        }}
    }});
"""

# The details of a job on a page that no longer holds the posting where the scraper looks for it
CHANGED_DETAILS = '<div data-testid="lazy-column"><h2>About the job</h2><p>Posting</p></div>'

# The locations the picker knows, as LinkedIn labels them, in the order it suggests them
LOCATIONS = {
    '103350119': 'Italy',
    '101282230': 'Germany',
    '106967730': 'Berlin, Germany',
    '100545973': 'Bavaria, Germany',
    '103644278': 'United States',
    '106932364': 'Rome, Latium, Italy',
}
# The location the account remembers, applied to a search without a geoId
ACCOUNT_GEO_ID = '103350119'

HISTORY_ORIGIN = 'JOB_SEARCH_PAGE_LOCATION_HISTORY'
SUGGESTION_ORIGIN = 'JOB_SEARCH_PAGE_LOCATION_SUGGESTION'
AUTOCOMPLETE_ORIGIN = 'JOB_SEARCH_PAGE_LOCATION_AUTOCOMPLETE'

# What the list holds before anything is typed: the account's recent locations, then LinkedIn's
# own picks
INITIAL_SUGGESTIONS = [
    (HISTORY_ORIGIN, '103644278'),
    (HISTORY_ORIGIN, '101282230'),
    (SUGGESTION_ORIGIN, '106932364'),
    (SUGGESTION_ORIGIN, '103350119'),
]

LOCATIONS_PATH = '/fake/locations'


def _suggestion(origin: str, geo_id: str) -> str:
    query = urlencode({'keywords': 'jobs', 'origin': origin, 'geoId': geo_id})
    href = f'https://www.linkedin.com/jobs/search-results/?{query}'
    return f'<a tabindex="0" href="{escape(href)}"><div><p><span>{escape(LOCATIONS[geo_id])}</span></p></div></a>'


def autocomplete(typed: str) -> str:
    """The suggestions for a typed name: the locations with a part that starts with it"""
    typed = typed.strip().lower()
    return ''.join(
        _suggestion(AUTOCOMPLETE_ORIGIN, geo_id)
        for geo_id, label in LOCATIONS.items()
        if typed and any(part.strip().lower().startswith(typed) for part in label.split(','))
    )


# The results count and the control naming the location applied. LinkedIn labels the control
# "Location <name>" in English only, so it carries no label here.
def _location_control(label: str, results: str = '99+ results') -> str:
    return f"""
        <header>
            <div componentkey="searchResultsHeaderComponent" id="searchResultsHeaderComponent">
                <div>
                    <p>{escape(results)}</p>
                    <div role="button" tabindex="0"
                        componentkey="6ab1d1d3-a41e-4e5c-890f-d288cc905e65" aria-expanded="false">
                        <div componentkey="6ab1d1d3-a41e-4e5c-890f-d288cc905e65">
                            <svg id="location-dot-outline-small" aria-hidden="true" width="16" height="16"></svg>
                            <p>{escape(label)}</p>
                            <svg id="caret-down-fill-small" aria-hidden="true" width="16" height="16"></svg>
                        </div>
                    </div>
                </div>
                <div>
                    <p role="button" aria-haspopup="dialog" aria-expanded="false">
                        <a href="#">How promoted jobs are ranked</a>
                    </p>
                </div>
            </div>
        </header>
        <div id="location-picker"></div>
    """


# The picker a click on the location control opens: a ProseMirror textbox holding the applied
# location, and the list of suggestions, fetched for what is typed once the typing pauses. A
# refused fetch leaves the list empty. Some clicks can be ignored, as a click is lost while the
# page hydrates, and the first Backspace can delete only the last character, as a DOM selection
# leaves a ProseMirror editor.
LOCATION_PICKER = """
    const control = document.querySelector(
        '[componentkey="searchResultsHeaderComponent"] div[role="button"]:not([aria-haspopup])'
    );
    const host = document.getElementById('location-picker');
    let ignoredClicks = PICKER.ignoredClicks;
    let corruptClear = PICKER.corruptClear;
    const normalized = text => text.split(/\\s+/).filter(Boolean).join(' ');
    control.addEventListener('click', () => {
        if (ignoredClicks > 0) {
            ignoredClicks--;
            return;
        }
        if (host.firstChild) {
            host.replaceChildren();
            control.setAttribute('aria-expanded', 'false');
            return;
        }
        control.setAttribute('aria-expanded', 'true');
        host.innerHTML = `
            <div data-testid="ui-core-tiptap-text-editor-wrapper">
                <div contenteditable="true" role="textbox" dir="auto" tabindex="0"
                    aria-label="Location" aria-placeholder="City, state, or country"
                    translate="no" class="tiptap ProseMirror"
                    componentkey="LocationTypeahead_TextEditor"><p></p></div>
            </div>
            <div id="semanticSearchBoxLocationList"
                componentkey="semanticSearchBoxLocationList">${PICKER.initial}</div>`;
        const editor = host.querySelector('[contenteditable]');
        const list = host.querySelector('#semanticSearchBoxLocationList');
        editor.querySelector('p').textContent = PICKER.applied;
        let timer;
        editor.addEventListener('keydown', event => {
            const paragraph = editor.querySelector('p');
            if (event.key !== 'Backspace' || !corruptClear || !paragraph) {
                return;
            }
            corruptClear = false;
            event.preventDefault();
            paragraph.textContent = paragraph.textContent.slice(0, -1);
            const range = document.createRange();
            range.selectNodeContents(paragraph);
            range.collapse(false);
            getSelection().removeAllRanges();
            getSelection().addRange(range);
        });
        editor.addEventListener('input', () => {
            clearTimeout(timer);
            timer = setTimeout(async () => {
                const typed = normalized(editor.innerText);
                if (!typed) {
                    list.innerHTML = PICKER.initial;
                    return;
                }
                const response = await fetch('LOCATIONS_PATH?q=' + encodeURIComponent(typed));
                const html = response.ok ? await response.text() : '';
                if (normalized(editor.innerText) === typed) {
                    list.innerHTML = html;
                }
            }, 300);
        });
    });
""".replace('LOCATIONS_PATH', LOCATIONS_PATH)


def search(
    geo_id: str | None = None,
    ignored_clicks: int = 0,
    corrupt_clear: bool = False,
    key_prefix: str = JOB_CARD_KEY_PREFIX,
    cards: list[RawJobRecord] = CARDS,
) -> tuple[str, str]:
    """
    The parts a page of results streams in: the first card comes with the page, the others later
    :param geo_id: str | None the geoId searched, None for the account's location
    :param ignored_clicks: int how many clicks on the location control open nothing
    :param corrupt_clear: bool whether the first Backspace in the picker's textbox deletes one
        character only
    :param key_prefix: str prefix of each job card's componentkey
    :param cards: list[RawJobRecord] the cards of the page
    """
    applied = LOCATIONS.get(geo_id or ACCOUNT_GEO_ID, LOCATIONS[ACCOUNT_GEO_ID])
    picker = {
        'applied': applied,
        'ignoredClicks': ignored_clicks,
        'corruptClear': corrupt_clear,
        'initial': ''.join(_suggestion(origin, geo) for origin, geo in INITIAL_SUGGESTIONS),
    }
    # Escaped so the JSON cannot end the script element
    config = json.dumps(picker).replace('</', '<\\/')
    return (
        f'{HEAD}{NAVIGATION}{_location_control(applied)}<main></main>'
        f'<script>{STREAM_DETAILS}{OPEN_CARDS}</script>'
        f'<script>const PICKER = {config};{LOCATION_PICKER}</script>'
        '<div componentkey="SearchResultsMainContent" data-testid="lazy-column">'
        + _cards(cards[:1], key_prefix),
        _cards(cards[1:], key_prefix) + '</div>',
    )


SEARCH = search()

# A page of results of two server-action jobs, each followed by the other
SERVER_ACTION_QUERY = 'server action'
SERVER_ACTION_SEARCH = (
    f'{HEAD}{NAVIGATION}{_location_control(LOCATIONS[ACCOUNT_GEO_ID], "2 results")}'
    f'<main></main><script>{STREAM_DETAILS}{OPEN_CARDS}{SERVER_ACTION_APPLY}</script>'
    '<div componentkey="SearchResultsMainContent" data-testid="lazy-column">'
    + _cards([_organic(job_id) for job_id in SERVER_ACTION_JOBS], JOB_CARD_KEY_PREFIX)
    + '</div>',
)


# The results of a Content search, shaped as the cards captured live, with every name, text and
# id invented

POST_ID = snowflake('2026-11-20T09:30:15')
RESHARING_ID = snowflake('2026-11-16T07:00:00')
RESHARED_ID = snowflake('2026-11-09T18:05:00')

MORE = '<button data-testid="expandable-text-button"><span>\u2026</span><span> more</span></button>'


def post_author(path: str, name: str, degree: str, *header: str) -> str:
    """The links around an author's picture, name and header, and the lines of that header"""
    href = f'https://www.linkedin.com{path}'
    lines = ''.join(f'<p><span>{text}</span></p>' for text in (name, degree) if text)
    return (
        f'<a href="{href}"><figure><svg role="img" aria-label="View {name}"></svg></figure></a>'
        f'<div><a href="{href}"><div aria-label="{name} Verified Profile {degree}">{lines}</div>'
        f'</a>{"".join(f"<p>{line}</p>" for line in header)}'
        f'<a href="{href}" aria-label="{name} Verified Profile {degree}"></a></div>'
        f'<button aria-label="Follow {name}"><span>Follow</span></button>'
        f'<button aria-label="Open control menu for post by {name}"></button>'
    )


def post_body(html: str) -> str:
    return f'<p><span data-testid="expandable-text-box">{html}{MORE}</span></p>'


def post_card(key: str, post_token: str, content: str, counts: tuple[str, str, str]) -> str:
    """A card, whose component key is key as is, with the token of its post as its last piece"""
    reactions, comments, reposts = counts
    card_key = key.removeprefix('update-card-focus')
    return (
        f'<div role="listitem" componentkey="{key}"><div componentkey="{card_key}">'
        f'<h2><span>Feed post</span></h2>{content}'
        '<button aria-label="Reaction button state: no reaction">'
        f'<span>{reactions}</span></button><button aria-label="Open reactions menu"></button>'
        f'<button aria-label="Comment"><span>{comments}</span></button>'
        f'<button aria-label="Repost"><span>{reposts}</span></button></div>'
        f'<div componentkey="{post_token}-replaceableCommentTools{card_key}'
        'FeedType_FLAGSHIP_SEARCH"></div></div>'
    )


def post_job(job_id: str) -> str:
    return (
        f'<a href="https://www.linkedin.com/jobs/view/{job_id}/?trackingId=q%3D&isJobSearch=false">'
        '<figure></figure><p><span>Developer</span></p><p>Acme</p>'
        '<button role="link"><span>View job</span></button></a>'
    )


SAFETY = 'https://www.linkedin.com/safety/go/?url='

PERSON_POST = post_card(
    'update-card-focuskA1-b2',
    token(1, POST_ID),
    post_author(
        '/in/ada-example/',
        'Ada Example',
        '\u2022 3rd+',
        '<span>Head of Engineering</span>',
        f'<a aria-label="Visit my website" href="{SAFETY}https%3A%2F%2Fada%2Eexample">'
        'Visit my website</a>',
        '<span>with <a aria-label="View all collaborators" href="/search/results/content/">'
        '<strong>3 others</strong></a>\u2022 3d \u2022 Edited \u2022 <svg></svg></span>',
    )
    + post_body(
        '<strong>We are hiring.</strong><br><br>Write to <a aria-label="Open mailto:jobs@acme'
        '.example" href="mailto:jobs@acme.example">us</a> or see '
        f'<a aria-label="Open https://acme.example/jobs" href="{SAFETY}https%3A%2F%2Facme'
        '%2Eexample%2Fjobs&amp;urlhash=x"><strong>https://acme.example/jobs</strong></a> at '
        '<a aria-label="View company: Acme" href="https://www.linkedin.com/company/acme/?a=1">'
        'Acme</a>'
    )
    + post_job('4438239210'),
    ('8', '\u200b', '1,204'),
)
RESHARE_POST = post_card(
    'update-card-focuskC3_d4',
    token(2, RESHARING_ID),
    post_author('/company/globex/', 'Globex', '', '<span>1w \u2022 <svg></svg></span>')
    + post_body('Join my team')
    + post_author(
        '/in/bob-sample/',
        'Bob Sample',
        '\u2022 2nd',
        '<span>Technical Leader</span>',
        '<span>2w \u2022 <svg></svg></span>',
    )
    + f'<a href="https://www.linkedin.com/feed/update/urn:li:share:{RESHARED_ID}/">'
    + post_body(
        'Open role:<br><span role="link" aria-label="Open https://careers.example/7"><strong>'
        'https://careers.example/7</strong></span>'
    )
    + f'</a>{post_job("4492629290")}',
    ('\u200b', '1', '\u200b'),
)
# Its token is of no known shape
UNDATED_POST = post_card(
    'update-card-focuskE5',
    'Zm9v',
    post_author('/showcase/acme-jobs/', 'Acme Jobs', '', '<span>2h \u2022 <svg></svg></span>')
    + post_body('Now hiring'),
    ('3', '2', '1'),
)
POST_CARDS = (PERSON_POST, RESHARE_POST, UNDATED_POST)


def unreadable_post(key: str) -> str:
    """A card showing neither an author nor any content of a post"""
    return post_card(f'update-card-focus{key}', token(1, POST_ID), '', ('', '', ''))


def posts(*cards: str) -> tuple[str, ...]:
    """A page of posts, whose cards after the first stream in"""
    first, *rest = cards
    return (
        f'{HEAD}{NAVIGATION}<main id="workspace"><div data-testid="lazy-column">{first}',
        f'{"".join(rest)}</div></main>',
    )


# The request the page makes for more posts once the end of its list comes into view
PAGINATION_PATH = '/flagship-web/rsc-action/actions/pagination'


def numbered_post(number: int, written_at: str = '2026-11-20T09:30:15') -> str:
    """A card whose key, author and text carry number, of a post written at written_at"""
    return post_card(
        f'update-card-focusn{number}',
        token(1, snowflake(written_at) + number),
        post_author(f'/in/author-{number}/', f'Author {number}', '', '<span>3d</span>')
        + post_body(f'Post {number}'),
        ('1', '1', '1'),
    )


# Asks for the next batch each time the end of the list comes into view of the workspace, and not
# again while it stays there. What is refused leaves the list as it was. A virtualized list keeps
# only its last batch, over the space the others took.
SCROLL_FOR_POSTS = f"""
<script>
    const workspace = document.querySelector('#workspace');
    const list = workspace.querySelector('[data-testid="lazy-column"]');
    const isVirtualized = list.hasAttribute('data-virtualized');
    let batch = 1;
    let isAsking = false;
    new IntersectionObserver(async entries => {{
        if (!entries.at(-1).isIntersecting || isAsking) {{
            return;
        }}
        isAsking = true;
        const response = await fetch('{PAGINATION_PATH}', {{
            method: 'POST', body: JSON.stringify({{batch}}),
        }});
        const cards = response.ok ? await response.text() : '';
        if (cards) {{
            batch += 1;
            if (isVirtualized) {{
                list.style.paddingTop = `${{list.scrollHeight}}px`;
                list.replaceChildren();
            }}
            list.insertAdjacentHTML('beforeend', cards);
        }}
        isAsking = false;
    }}, {{root: workspace}}).observe(workspace.querySelector('#end'));
</script>
"""


def scrollable_posts(*cards: str, is_virtualized: bool = False) -> tuple[str, ...]:
    """A page of posts that scrolls in its workspace, as LinkedIn's does, and asks for more there"""
    return (
        f'{HEAD}<style>body {{ margin: 0 }} #workspace {{ height: 600px; overflow: scroll }}'
        '[role="listitem"] { height: 700px }</style>'
        f'{NAVIGATION}<main id="workspace"><div data-testid="lazy-column"'
        f'{" data-virtualized" if is_virtualized else ""}>{"".join(cards)}</div>'
        f'<div id="end" style="height: 1px"></div></main>{SCROLL_FOR_POSTS}',
    )


NO_POSTS = (
    f'{HEAD}{NAVIGATION}<main id="workspace"><h2>No results found</h2>'
    '<p>Try removing filters or rephrasing your search.</p>'
    '<div><button>Edit search</button></div></main>',
)
