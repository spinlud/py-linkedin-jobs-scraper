"""Pages shaped as LinkedIn's, holding the strings the unit tests captured live."""

from __future__ import annotations

import json
from html import escape
from urllib.parse import urlencode

from linkedin_jobs_scraper.utils.job_record import RawJobDetails, RawJobRecord
from tests.unit.test_apply_link import CAPTURED_APPLY_SITE, CAPTURED_NAVIGATION
from tests.unit.test_job_details import FRESH, REPOSTED, SAFETY_HREF, details
from tests.unit.test_job_record import EASY_APPLY_PROMOTED, ORGANIC, VERIFIED_PROMOTED

# Without an icon of its own a page makes Chrome ask for /favicon.ico
HEAD = '<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">'
NAVIGATION = '<nav data-testid="primary-nav">Jobs</nav>'

HOME_TEXT = 'Welcome to your professional community'
HOME = f'{HEAD}<p>{HOME_TEXT}</p>'
SIGNED_OUT = f'{HEAD}<form class="login__form">Sign in</form>'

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


def job_details(job_id: str) -> str:
    job = JOBS[job_id]
    anchors = ''.join(
        f'<a href="{escape(anchor["href"])}" aria-label="{escape(anchor["label"])}">'
        f'{escape(anchor["text"])}</a>'
        for anchor in job['anchors']
    )
    posting = job['description_html'].replace('<h2 class="cfsjq5">About the job</h2>', '')
    company = ''.join(f'<span>{escape(text)}</span>' for text in job['company_texts'])
    return f"""
        <div data-testid="lazy-column">
            {_image(job['company_img'])}{_paragraphs(job['top_texts'])}{anchors}
            {_buttons(job['button_labels'])}
            <div componentkey="934fb97d-ca4a-4f88-9665-aaf07fc70913">
                <h2>About the job</h2>
                <div data-testid="expandable-text-box">{posting}<button>… more</button></div>
            </div>
            <div componentkey="JobDetails_AboutTheCompany_{job_id}">
                <h2>About the company</h2><div><img src="data:,"><p>{company}</p></div>
            </div>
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
        const jobId = document.querySelector('[componentkey^="JobDetails_AboutTheCompany_"]')
            .getAttribute('componentkey').replace(/[^0-9]/g, '');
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

# The components of a job arrive empty. The posting fills in first, the company later.
STREAM_DETAILS = """
    function streamDetails(root) {
        root.querySelectorAll('[data-testid="lazy-column"] > [componentkey]').forEach((component, index) => {
            const contents = [...component.childNodes];
            component.replaceChildren();
            setTimeout(() => component.append(...contents), 150 * (index + 1));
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
        f'{HEAD}{NAVIGATION}<main>{job_details(job_id)}</main>'
        f'<script>{STREAM_DETAILS}{SERVER_ACTION_APPLY} '
        'streamDetails(document.querySelector("main"));</script>'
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
        streamDetails(panel);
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


def _location_control(label: str, results: str = '99+ results') -> str:
    return f"""
        <div componentkey="searchResultsHeaderComponent" id="searchResultsHeaderComponent">
            <p>{escape(results)}</p>
            <div role="button" tabindex="0" aria-label="Location {escape(label)}"
                componentkey="6ab1d1d3-a41e-4e5c-890f-d288cc905e65" aria-expanded="false">
                <div componentkey="6ab1d1d3-a41e-4e5c-890f-d288cc905e65">
                    <svg id="location-dot-outline-small" aria-hidden="true" width="16" height="16"></svg>
                    <p>{escape(label)}</p>
                    <svg id="caret-down-fill-small" aria-hidden="true" width="16" height="16"></svg>
                </div>
            </div>
        </div>
        <div id="location-picker"></div>
    """


# The picker a click on the location control opens: a ProseMirror textbox holding the applied
# location, and the list of suggestions, fetched for what is typed once the typing pauses. A
# refused fetch leaves the list empty. Some clicks can be ignored, as a click is lost while the
# page hydrates, and the first Backspace can delete only the last character, as a DOM selection
# leaves a ProseMirror editor.
LOCATION_PICKER = """
    const control = document.querySelector('[aria-label^="Location "]');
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
) -> tuple[str, str]:
    """
    The parts a page of results streams in: the first card comes with the page, the others later
    :param geo_id: str | None the geoId searched, None for the account's location
    :param ignored_clicks: int how many clicks on the location control open nothing
    :param corrupt_clear: bool whether the first Backspace in the picker's textbox deletes one
        character only
    :param key_prefix: str prefix of each job card's componentkey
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
        + _cards(CARDS[:1], key_prefix),
        _cards(CARDS[1:], key_prefix) + '</div>',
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
