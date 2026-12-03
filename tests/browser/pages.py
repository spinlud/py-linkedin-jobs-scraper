"""Pages shaped as LinkedIn's, holding the strings the unit tests captured live."""

from __future__ import annotations

from html import escape

from linkedin_jobs_scraper.utils.job_record import RawJobDetails, RawJobRecord
from tests.unit.test_job_details import FRESH, REPOSTED, SAFETY_HREF, details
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
    '4493630969': details('4493630969', 'Italy · 1 year ago · Over 100 people clicked apply'),
}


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

DETAILS_PATH = '/fake/details/'


def _paragraphs(texts: list[str]) -> str:
    return ''.join('<p>' + escape(text).replace('\n', '<br>') + '</p>' for text in texts)


def _buttons(labels: list[str]) -> str:
    return ''.join(f'<button aria-label="{escape(label)}"></button>' for label in labels)


def _image(src: str) -> str:
    return f'<img src="{escape(src)}">' if src else ''


def _cards(cards: list[RawJobRecord]) -> str:
    html = ''
    for card in cards:
        key = f'job-card-component-ref-{card["job_id"]}'
        html += (
            f'<div role="button" componentkey="{key}"><div componentkey="{key}">'
            f'{_image(card["card_img"])}{_paragraphs(card["card_texts"])}'
            f'{_buttons(card["card_labels"])}</div></div>'
        )
    return html


COMPANY_HREF = 'https://www.linkedin.com/company/lex-room/life/'
COMPANY_BIO = 'Lexroom builds software for lawyers.'


def _spans(texts: list[str]) -> str:
    return ''.join(f'<p><span>{escape(text)}</span></p>' for text in texts)


def job_details(job_id: str, company_bio: bool = False) -> str:
    """The column of a job's details, with the company's bio as the single job page shows it.
    Every component is keyed by an id unrelated to the job's."""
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
        f'<div data-testid="expandable-text-box"><p>{COMPANY_BIO}</p><button>… more</button></div>'
        if company_bio
        else ''
    )
    return f"""
        <div data-testid="lazy-column">
            {_image(job['company_img'])}{_paragraphs(job['top_texts'])}{anchors}
            {_buttons(job['button_labels'])}
            <div componentkey="934fb97d-ca4a-4f88-9665-aaf07fc70913">
                <h2>About the job</h2>
                <div data-testid="expandable-text-box">{posting}<button>… more</button></div>
            </div>
            <div componentkey="526f5016-752c-4d39-bf88-90ad609d1f0a">
                <div><div><h2>About the company</h2></div><div>
                    <div><a href="{COMPANY_HREF}"><img src="data:,">{_spans(name)}</a></div>
                    <div>{_spans(rest)}</div>{bio}
                </div></div>
            </div>
        </div>
    """


# The components of a job arrive empty and fill in one after the other: in the order of the
# page, or the last one first, as the company's section can on the single job page
STREAM_DETAILS = """
    function streamDetails(root, lastFirst) {
        const components = root.querySelectorAll('[data-testid="lazy-column"] > [componentkey]');
        components.forEach((component, index) => {
            const contents = [...component.childNodes];
            const turn = lastFirst ? components.length - index : index + 1;
            component.replaceChildren();
            setTimeout(() => component.append(...contents), 150 * turn);
        });
    }
"""


def single_job(job_id: str) -> str:
    if job_id not in JOBS:
        return (
            f'{HEAD}{NAVIGATION}<main><p>Unable to load the page</p><p>Job id provided may not be '
            'valid or the job posting has been removed.</p></main>'
        )
    return (
        f'{HEAD}{NAVIGATION}<main>{job_details(job_id, company_bio=True)}</main>'
        f'<script>{STREAM_DETAILS} streamDetails(document.querySelector("main"), true);</script>'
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
        const card = event.target.closest('[role="button"]');
        if (card) {{
            openDetails(card.getAttribute('componentkey').replace(/[^0-9]/g, ''));
        }}
    }});
"""

# The results count and the control naming the location applied. LinkedIn labels the control
# "Location <name>" in English only, so it carries no label here.
RESULTS_HEADER = (
    '<header><div componentkey="searchResultsHeaderComponent"><div><p>99+ results</p>'
    '<div role="button" tabindex="0" componentkey="6ab1d1d3-a41e-4e5c-890f-d288cc905e65" '
    'aria-expanded="false"><div><svg aria-hidden="true"></svg><p>Italy</p>'
    '<svg aria-hidden="true"></svg></div></div></div><div><p role="button" '
    'aria-haspopup="dialog" aria-expanded="false"><a href="#">How promoted jobs are ranked</a>'
    '</p></div></div></header>'
)

# The parts a page of results streams in: the first card comes with the page, the others later
SEARCH = (
    f'{HEAD}{NAVIGATION}{RESULTS_HEADER}'
    f'<main></main><script>{STREAM_DETAILS}{OPEN_CARDS}</script>' + _cards(CARDS[:1]),
    _cards(CARDS[1:]),
)
