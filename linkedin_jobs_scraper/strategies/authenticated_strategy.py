import asyncio
import traceback
from collections.abc import Awaitable, Callable
from datetime import datetime
from random import uniform
from time import monotonic
from typing import TYPE_CHECKING, Final, Literal, NamedTuple, Protocol, TypedDict
from urllib.parse import urlencode, urlsplit

from ..config import Config
from ..events import EventBegin, EventMetrics, EventNotFound, Events
from ..exceptions import (
    CallbackException,
    InvalidCookieException,
    LocationResolutionError,
    PageStructureError,
)
from ..query import Query
from ..utils.browser import Page, Response, navigate
from ..utils.browser_errors import BROWSER_ERRORS, BrowserClosedError
from ..utils.constants import FEED_URL, HOME_URL, JOBS_SEARCH_RESULTS_URL, JOBS_URL
from ..utils.job_record import (
    JobDetails,
    RawJobDetails,
    ResultsTotal,
    decode_safety_redirect,
    parse_job_details,
    parse_job_record,
    parse_navigation_apply_link,
    parse_results_total,
)
from ..utils.location_picker import (
    APPLIED_LOCATION_TIMEOUT,
    LOCATION_CACHE,
    LocationPickerError,
    PickedLocation,
    location_matches,
    pick_location,
    read_applied_location,
)
from ..utils.logger import debug, error, info, warn
from ..utils.page_script import (
    SCRIPT_TIMEOUT,
    Deadline,
    PageAnswerError,
    as_int,
    as_mapping,
    as_str,
    as_texts,
    read_job_details,
    read_job_record,
    read_throttle_reading,
    read_value,
    run_script,
)
from ..utils.session import (
    REMEMBER_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    delete_session_cookie,
    get_cookie,
    get_session_cookie,
    is_linkedin_url,
    is_on_linkedin,
    is_sign_in_path,
    read_cookie,
    set_remember_me_cookies,
    set_session_cookie,
    wait_for_linkedin,
)
from ..utils.session_source import missing_session_message
from ..utils.url import override_query_params

if TYPE_CHECKING:
    from ..linkedin_scraper import LinkedinScraper

# Every job card carries a `componentkey` of this prefix followed by its job id. The class
# names on the page are generated at build time, so this key is the stable way to find a
# card and the only way to address a job.
JOB_CARD_KEY_PREFIX = 'job-card-component-ref-'

# Number of results LinkedIn serves per page, used to build the `start` query param.
PAGINATION_SIZE = 25

# LinkedIn stops serving results past start=1000, so an unlimited run (limit=0) paginates
# no further than this regardless of how many results the query reports.
MAX_RESULTS_CEILING = 1000

# Pause before the second attempt at opening a page of results.
PAGINATION_RETRY_DELAY = 2

# What LinkedIn answers a run that is going too fast with. The response carries no body, so
# Chrome replaces it with its own error page: nothing on that page can be waited for, and
# the navigation timing entry is the only thing left that still knows the status.
THROTTLED_STATUS = 429

# Waits before asking again for a page that came back throttled. Only time clears a 429, and
# a run that has already been told to slow down gets told again, so the wait grows.
# The waits are fixed because LinkedIn sends no `Retry-After` (measured).
THROTTLE_BACKOFF_DELAYS = (5, 15, 45)

# Two runs refused at the same moment must not ask again at the same moment: they would be
# refused together, wait together and collide again. The ladder keeps its shape and each wait
# is drawn around the step, rather than replacing it with a draw from zero - a 429 is cleared
# by time, so an attempt made too early is an attempt spent for nothing.
THROTTLE_BACKOFF_JITTER = 0.5

# The resource timing buffer holds 250 entries by default and silently drops everything past
# them, which a page of results fills on its own. Raising it is preferred to clearing it:
# `clearResourceTimings` would destroy timing data the page itself may be reading.
RESOURCE_TIMING_BUFFER_SIZE = 1000

# The results list is streamed in by the server, so ids are read only once the set of cards
# has held still for this long.
LIST_SETTLE_QUIET_PERIOD = 1
LIST_SETTLE_TIMEOUT = 8

# How long a card may be absent from the page before it is taken to have left it, rather
# than to be momentarily detached by a re-render.
MISSING_ITEM_GRACE = 1

# How many times a location may have its session rebuilt before it is given up on. A session
# that is refused again as soon as it has been reissued is not going to be fixed by asking a
# third time, and without a cap that pair of events loops forever.
MAX_SESSION_RECOVERIES = 2

# A navigation returns as soon as its response starts to arrive, before the response carrying
# the session cookie is processed.
SESSION_WAIT_TIMEOUT = 10

# The results are streamed in after the page shell, and a navigation does not wait for either,
# so this wait has to tolerate a slow first paint.
CONTAINER_WAIT_TIMEOUT = 15

# How often a polling loop asks the page again

POLL_INTERVAL = 0.1

# The same, for the loops that follow a single job's components as they stream in
FAST_POLL_INTERVAL = 0.05

# A single job page is a full page load, so its detail components get as long to appear as
# a page of results does.
SINGLE_JOB_PANEL_TIMEOUT = 15

# How many jobs in a row may fail, with nothing throttled and the session still held, before the
# run concludes that LinkedIn's page no longer has the structure it reads. One failure is a job
# LinkedIn did not serve; a streak of them is every job failing the same way.
MAX_CONSECUTIVE_JOB_FAILURES = 5

# What a run raises once the page no longer holds what the scraper reads
PAGE_STRUCTURE_MESSAGE = (
    "LinkedIn's page structure may have changed, so this version of the scraper cannot read it"
)

# The path of the request a server-action apply button makes, whose answer names the apply site
NAVIGATION_ACTION_PATH = '/rsc-action/actions/navigation'

# The modal a server-action apply button opens: "Share your profile?" today, whose Continue
# would share the member's profile with the job poster, so it is only ever dismissed
DIALOG_SELECTOR = 'dialog, [role="dialog"]'
# A closed <dialog>, or one kept hidden in the page, renders no box and is not counted
DIALOG_OPEN_SCRIPT = (
    '(selector) => Array.from(document.querySelectorAll(selector))'
    '.some(e => e.getClientRects().length > 0)'
)

# Seconds the modal gets to mount after the answer arrives, and then to go once dismissed
DIALOG_TIMEOUT = 1


class Selectors:
    chatPanel = '.msg-overlay-list-bubble'
    job_cards = f'[role="button"][componentkey^="{JOB_CARD_KEY_PREFIX}"]'
    # The clickable cards of the results column, whatever key they carry
    result_cards = '[componentkey="SearchResultsMainContent"] div[role="button"]'
    applyBtn = '[aria-label="Apply on company website"]'
    globalAlertDismissBtn = 'button.artdeco-global-alert__dismiss'
    # The signed in navigation: its test id, its component, or a link it alone holds
    appShell = ', '.join(
        [
            '[data-testid="primary-nav"]',
            '[componentkey="primaryNavLinksComponentRef"]',
            *(
                f'nav a[href^="{origin}/{path}"]'
                for path in ('mynetwork', 'messaging', 'notifications')
                for origin in ('', HOME_URL)
            ),
        ]
    )
    # The sign in screen on both of LinkedIn's stacks: the server-driven one, without a form
    # and with generated input ids, and the legacy one
    signInForm = ', '.join(
        [
            '[data-sdui-screen$=".Login"]',
            'form[action*="login-submit"]',
            'input[type="password"]',
            'input[autocomplete~="username"]',
        ]
    )
    # What only a logged out page shows. The links are LinkedIn's own, root-relative or on its
    # origin, so a link to another site's /login in a job's description never matches.
    guestMarkers = ', '.join(
        [
            '[data-sdui-screen*="guestexperiences"]',
            signInForm,
            *(
                f'a[href^="{origin}/{path}"]'
                for path in ('login', 'signup')
                for origin in ('', HOME_URL)
            ),
        ]
    )


def get_job_card_selector(job_id: str) -> str:
    """
    Build the selector addressing the card of a job by its id
    :param job_id: str
    :return: str
    """
    return f'[role="button"][componentkey="{JOB_CARD_KEY_PREFIX}{job_id}"]'


# Reads the job ids of the cards on the page, in display order. A card nests a second
# element carrying the same key, hence the de-duplication.
GET_JOB_IDS_SCRIPT = r"""(prefix) => {
    const keys = Array.from(document.querySelectorAll(`[componentkey^="${prefix}"]`))
        .map(e => e.getAttribute('componentkey').slice(prefix.length))
        .filter(e => /^\d+$/.test(e));
    return [...new Set(keys)];
}"""

# Collects the raw pieces of one card for `parse_job_record`; no interpretation happens here
READ_JOB_CARD_SCRIPT = r"""([selector, jobId]) => {
    const card = document.querySelector(selector);

    if (!card) {
        return null;
    }

    const img = card.querySelector('img');

    return {
        job_id: jobId,
        card_texts: Array.from(card.querySelectorAll('p')).map(e => e.innerText || ''),
        card_labels: Array.from(card.querySelectorAll('button[aria-label]'))
            .map(e => e.getAttribute('aria-label')),
        card_img: img ? (img.getAttribute('src') || '') : '',
    };
}"""

# Whether a link goes to a company's page: what tells the company's bio from the posting, and
# "About the company" from the other sections when it does not carry its key
IS_COMPANY_LINK = r"""
    const isCompanyLink = a => {
        try {
            return new URL(a.href, location.href).pathname.startsWith('/company/');
        } catch (e) {
            // An href no URL can be made of goes nowhere
            return false;
        }
    };
"""

# Finds a job's "About the job" section, or null while it is not on the page. The section has
# no stable key of its own and its heading is in the account's language, so it is the first
# posting box of the job's column, up to its nearest container with a heading, whose container
# holds no company link outside the box: that one is the company's own bio, which on the single
# job page can arrive before the posting. A link to a company inside the posting itself does not
# count. The column is tied to the job by a link to the job's own page, or on the single job page
# by that page being the one on screen.
FIND_ABOUT_THE_JOB = (
    IS_COMPANY_LINK
    + r"""
    // The nearest container of el inside column holding a heading, null when only column does
    const findSectionWithHeading = (el, column) => {
        let section = el.parentElement;
        while (section && section !== column && !section.querySelector('h2')) {
            section = section.parentElement;
        }
        return section && section !== column ? section : null;
    };

    const findAboutTheJob = jobId => {
        const path = `/jobs/view/${jobId}/`;
        const onJobPage = location.pathname.startsWith(path);

        for (const box of document.querySelectorAll('[data-testid="expandable-text-box"]')) {
            const column = box.closest('[data-testid="lazy-column"]') || document.body;
            const linked = Array.from(column.querySelectorAll('a[href]'))
                .some(a => new URL(a.href, location.href).pathname.startsWith(path));

            if (!onJobPage && !linked) {
                continue;
            }

            const section = findSectionWithHeading(box, column);

            if (!section) {
                continue;
            }

            const isCompanyBio = Array.from(section.querySelectorAll('a[href]'))
                .some(a => !box.contains(a) && isCompanyLink(a));

            if (!isCompanyBio) {
                return {section, column};
            }
        }

        return null;
    };
"""
)

# Collects the raw pieces of a job's detail components for `parse_job_details`, on the search
# panel and on the single job page alike: the "About the job" section, the "About the company"
# section, and the top card, which is what precedes "About the job" in its column. "About the
# company" carries a key made of the job's id. Without it, it is the section, after "About the
# job", around the first company link outside a posting box (a bio's own links are inside one):
# its nearest container with a heading that does not hold "About the job" too. Returns null
# until "About the job" is there.
#
# The slot of the people one can reach out to is keyed by the job's id and lies above "About the
# job", yet it says nothing about the job itself: what it holds is returned apart, and left out of
# the top card. It is settled once it holds text, or is left with no children; before that it is
# absent, or a skeleton without text.
READ_JOB_DETAILS_SCRIPT = (
    r"""(jobId) => {"""
    + FIND_ABOUT_THE_JOB
    + r"""
    const found = findAboutTheJob(jobId);

    if (!found) {
        return null;
    }

    const {section: about, column} = found;

    const findCompany = () => {
        const keyed = column.querySelector(
            `[componentkey="JobDetails_AboutTheCompany_${jobId}"]`);

        if (keyed) {
            return keyed;
        }

        const link = Array.from(column.querySelectorAll('a[href]')).find(a =>
            !about.contains(a)
            && (about.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING)
            && !a.closest('[data-testid="expandable-text-box"]')
            && isCompanyLink(a));

        const section = link ? findSectionWithHeading(link, column) : null;

        return section && !section.contains(about) ? section : null;
    };

    const company = findCompany();
    const people = document.querySelector(
        `[componentkey="JobDetailsPeopleWhoCanHelpSlot_${jobId}"]`);
    const above = selector => Array.from(column.querySelectorAll(selector))
        .filter(e => (about.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_PRECEDING)
            && !(people && people.contains(e)));
    const img = above('img')[0];
    // The posting itself; the rest of the component is its heading and sections such as
    // "Benefits found in job post"
    const description = about.querySelector('[data-testid="expandable-text-box"]') || about;
    const companyBox = company
        ? company.querySelector('[data-testid="expandable-text-box"]')
        : null;

    const hasText = e => (e.innerText || '').trim() !== '';

    const isProfileLink = a => {
        try {
            return new URL(a.href, location.href).pathname.startsWith('/in/');
        } catch (e) {
            return false;
        }
    };

    const profileLinks = root => [root, ...root.querySelectorAll('a[href]')]
        .filter(isProfileLink)
        .map(a => a.href);

    // "Message" and "Show all", as opposed to a link or button wrapping a person's card
    const isInControl = e => {
        const control = e.closest('a[href], button');
        return Boolean(control) && !isProfileLink(control) && !control.querySelector('figure');
    };

    // The people of an element below a group's heading. A person has one figure, with or without
    // a photo, and at most one profile: an element with more of either holds several people.
    const readMembers = root => {
        const links = profileLinks(root);
        const profiles = new Set(links.map(link => new URL(link).pathname));

        if (profiles.size > 1 || root.querySelectorAll('figure').length > 1) {
            return Array.from(root.children).flatMap(readMembers);
        }

        const texts = Array.from(root.querySelectorAll('p'))
            .filter(e => !isInControl(e))
            .map(e => e.innerText || '');

        return texts.some(text => text.trim()) ? [{texts, link: links[0] || ''}] : [];
    };

    // A group is a container that starts with its heading, a paragraph; each further paragraph
    // directly inside it starts another group
    const readGroups = root => {
        const [first, ...rest] = root.children;

        if (!first || first.tagName !== 'P' || !hasText(first) || rest.length === 0) {
            return Array.from(root.children).flatMap(readGroups);
        }

        const groups = [];
        for (const child of root.children) {
            if (child.tagName !== 'P') {
                groups[groups.length - 1].members.push(...readMembers(child));
            } else if (hasText(child)) {
                groups.push({heading: child.innerText, members: []});
            }
        }
        return groups;
    };

    return {
        job_id: jobId,
        top_texts: above('p').map(e => e.innerText || ''),
        anchors: above('a').map(e => ({
            text: e.innerText || '',
            href: e.href || '',
            label: e.getAttribute('aria-label') || '',
        })),
        button_labels: above('button[aria-label]').map(e => e.getAttribute('aria-label')),
        image_labels: above('[role="img"][aria-label]').map(e => e.getAttribute('aria-label')),
        company_img: img ? (img.getAttribute('src') || '') : '',
        description_text: description.innerText || '',
        description_html: description.innerHTML || '',
        about_texts: Array.from(about.querySelectorAll('h1, h2, h3, h4, h5, h6, p'))
            .filter(e => !description.contains(e) && !e.contains(description))
            .map(e => e.innerText || ''),
        company_texts: company
            ? Array.from(company.querySelectorAll('p, span'))
                .filter(e => e.children.length === 0 && !(companyBox && companyBox.contains(e)))
                .map(e => e.innerText || '')
            : [],
        company_description_text: companyBox ? companyBox.innerText || '' : '',
        people_settled: Boolean(people) && (people.children.length === 0 || hasText(people)),
        people_groups: people ? readGroups(people) : [],
    };
}"""
)

# The single job page's own answer for an id that does not exist or a posting that was taken
# down: "Unable to load the page / Job id provided may not be valid or the job posting has been
# removed." The page has no "About the job" section in that state, so the text is the only
# marker.
JOB_NOT_FOUND_TEXT = 'Job id provided may not be valid or the job posting has been removed'

# Returns 'details' once the job's detail components are on the page, 'not-found' when the
# page says the job does not exist, null while neither
SINGLE_JOB_STATE_SCRIPT = (
    r"""([jobId, notFoundText]) => {"""
    + FIND_ABOUT_THE_JOB
    + r"""
    if (findAboutTheJob(jobId)) {
        return 'details';
    }

    const main = document.querySelector('main') || document.body;
    return main && (main.innerText || '').includes(notFoundText) ? 'not-found' : null;
}"""
)

# The language a page is rendered in. Once signed in it is the account's own preference, which
# Chrome's --lang does not override; the logged out home page follows the visitor's country.
READ_PAGE_LANGUAGE_SCRIPT = "() => document.documentElement.lang || ''"


def is_non_english(lang: str) -> bool:
    """
    Whether a page's language is a known one other than English
    :param lang: str the html lang attribute, '' when the page names none
    :return: bool
    """
    return lang != '' and not lang.lower().startswith('en')


# What SINGLE_JOB_STATE_SCRIPT reports once the single job page has settled
SingleJobState = Literal['details', 'not-found']


def read_single_job_state(answer: object) -> SingleJobState | None:
    if not answer:
        return None
    if answer == 'details':
        return 'details'
    if answer == 'not-found':
        return 'not-found'
    raise PageAnswerError(f'single job state: expected details or not-found, found {answer!r}')


# Returns the text of the results count ("48 results", "99+ results"), matched by shape
RESULTS_TOTAL_TEXT_SCRIPT = r"""() => {
    const el = Array.from(document.querySelectorAll('p, span, h1, h2, div'))
        .find(e => e.children.length === 0 && /^[\d,]+\+? results?$/.test(e.textContent.trim()));
    return el ? el.textContent.trim() : '';
}"""


class Rendered(TypedDict):
    success: Literal[True]


class CardNotRendered(TypedDict):
    success: Literal[False]
    # Whether the card left the page, rather than never rendering
    missing: bool
    error: str


class Failure(TypedDict):
    success: Literal[False]
    error: str


# How one job of the results list ended: delivered, skipped on what its details say, passed over
# before its details were asked for, failed, or failed on a session LinkedIn has since cleared
JobOutcome = Literal['processed', 'skipped', 'ignored', 'failed', 'session-lost']


class ApplyLinkFound(TypedDict):
    success: Literal[True]
    apply_link: str


def jittered_backoff(base: float) -> float:
    """
    Return a wait drawn around a step of the backoff ladder
    :param base: float the step of the ladder
    :return: float
    """

    return base * uniform(1 - THROTTLE_BACKOFF_JITTER, 1 + THROTTLE_BACKOFF_JITTER)


class PageOfJobs(NamedTuple):
    """How a page of jobs ended: the index of the first job not reached, whether the session
    was lost, and the last throttle reading."""

    next_index: int
    session_lost: bool
    throttled_resources: tuple[float, int] | None


class ResourceReading(NamedTuple):
    """The throttle reading to compare the next one against, and whether LinkedIn refused a
    request of the document since the previous one: None when the two readings cannot be
    compared."""

    reading: tuple[float, int] | None
    refused: bool | None


class RunProgress:
    """How far one search of one location has got: its limit, the jobs it has delivered or
    skipped, the session recoveries it has left and the jobs that have failed in a row. Each run
    creates its own."""

    __slots__ = (
        'failure_streak',
        'is_unlimited',
        'limit',
        'processed_ids',
        'recoveries',
        'seen_ids',
    )

    def __init__(self, limit: int) -> None:
        # A limit of 0 means "scrape everything LinkedIn will serve": the loops run without a
        # processed count cap, stopping instead when a page yields no new job id or the
        # pagination ceiling is reached.
        self.limit = limit
        self.is_unlimited = limit == 0
        # A page is re-opened whenever the session has to be rebuilt part way through it, so
        # the jobs already delivered or skipped as promoted are remembered for the whole
        # location rather than per page. It also covers LinkedIn re-rendering a card it has
        # already shown. The limit counts delivered jobs only, so it is never read from here.
        self.processed_ids: set[str] = set()
        # Every id of the pages already scraped, delivered or not: a skipped or failed job
        # repeated on the next page is no new result either.
        self.seen_ids: set[str] = set()
        self.recoveries = 0
        # Jobs failed one after another, across pages, on a session still held and with nothing
        # throttled
        self.failure_streak = 0

    def wants_more(self, processed: int) -> bool:
        return self.is_unlimited or processed < self.limit

    def reached_limit(self, processed: int) -> bool:
        return not self.is_unlimited and processed == self.limit

    def is_exhausted(self, job_ids: list[str]) -> bool:
        # LinkedIn serves the last page repeatedly once results run out, so a page carrying
        # no id that has not already been seen marks the end of the results and stops
        # pagination, whatever the limit.
        return bool(job_ids) and all(
            job_id in self.seen_ids or job_id in self.processed_ids for job_id in job_ids
        )

    def is_past_ceiling(self, pagination_index: int) -> bool:
        # LinkedIn stops serving results past MAX_RESULTS_CEILING, so no run advances start
        # beyond it.
        return pagination_index * PAGINATION_SIZE >= MAX_RESULTS_CEILING

    def pagination_end(self, pagination_index: int, results: ResultsTotal) -> str | None:
        """
        Why the page at pagination_index holds no result, before it is opened
        :param pagination_index: int the page about to be opened
        :param results: ResultsTotal the total the first page reported
        :return: str the reason to stop paginating, or None when the page may hold results
        """

        if self.is_past_ceiling(pagination_index):
            return (
                f'Reached the pagination ceiling of {MAX_RESULTS_CEILING} results, '
                f'LinkedIn serves no more past it, stop'
            )
        # An exact total says where the results end. A capped or unread one says nothing, so
        # those searches go on until a page has no new job.
        if (
            results.total is not None
            and not results.capped
            and pagination_index * PAGINATION_SIZE >= results.total
        ):
            return f'Reached the {results.total} results LinkedIn reported, stop'
        return None

    def record_failure(self) -> bool:
        """
        Add a failed job to the streak
        :return: bool True once MAX_CONSECUTIVE_JOB_FAILURES jobs have failed in a row
        """
        self.failure_streak += 1
        return self.failure_streak >= MAX_CONSECUTIVE_JOB_FAILURES

    def reset_failures(self) -> None:
        self.failure_streak = 0

    def spend_recovery(self) -> bool:
        """
        Take one session recovery from the budget
        :return: bool False when none is left
        """
        if self.recoveries >= MAX_SESSION_RECOVERIES:
            return False
        self.recoveries += 1
        return True


class Emit(Protocol):
    """Runs the callbacks registered for an event"""

    def __call__(self, event: Events, *args: object) -> Awaitable[None]: ...


class AuthenticatedStrategy:
    # Every query shares the one instance, so the state of a query stays in locals. Only
    # whether the interface language was checked spans the queries of a run.
    __slots__ = ('emit', 'language_checked', 'scraper')

    def __init__(self, scraper: 'LinkedinScraper', emit: Emit) -> None:
        self.scraper: Final = scraper
        self.emit: Final = emit
        self.language_checked = False

    def start_run(self) -> None:
        """
        Begin a run of the scraper, whose first signed in page has its language checked
        :return: None
        """
        self.language_checked = False

    async def _check_language(self, page: Page, tag: str) -> None:
        """
        Warn, once a run, when a signed in page is not in English

        The parsers read LinkedIn's English text, so another language leaves fields empty
        without failing. Only a signed in page tells the account's language.

        :param page: Page a signed in search results or single job page
        :param tag: str
        :return: None
        """

        if self.language_checked:
            return

        try:
            lang = as_str(await run_script(page, READ_PAGE_LANGUAGE_SCRIPT), 'html lang')
        except (PageAnswerError, *BROWSER_ERRORS) as e:
            # The next signed in page is checked instead
            debug(tag, 'Failed to read the language of the page', e)
            return

        self.language_checked = True

        if is_non_english(lang):
            warn(
                tag,
                f'LinkedIn shows this account in {lang!r}, not English, so fields read from '
                'its text (dates, applicants, employees, Easy Apply, promoted) come back empty. '
                'Set the language of the LinkedIn account to English in Settings & Privacy > '
                'Account preferences > Language',
            )

    @staticmethod
    async def _is_authenticated_session(page: Page) -> bool:
        """
        Return True if authenticated session cookie is set, False otherwise
        :param page: Page
        :return:
        """
        return await get_session_cookie(page) is not None

    @staticmethod
    async def _is_session_lost(page: Page) -> bool:
        """
        Return True when the browser is on LinkedIn and holds no session

        The two questions have to be asked together. Throttling and a retired session look
        alike - a page that will not render - and the cookie alone cannot tell them apart,
        because a throttled request leaves the browser on an error page whose jar is empty.
        Answering a 429 by authenticating again would spend a working credential on a moment
        of load shedding.

        The browser holds its cookies for every site, so the jar is read for the url on screen,
        which has to be LinkedIn's as well: a navigation can commit between the two reads.
        Nothing is awaited between checking page.url and read_cookie reading it.

        :param page: Page
        :return: bool
        """

        try:
            return (
                await is_on_linkedin(page)
                and is_linkedin_url(page.url)
                and await read_cookie(page, SESSION_COOKIE_NAME) is None
            )
        except (PageAnswerError, *BROWSER_ERRORS) as e:
            # An answer that cannot be read says nothing about the session
            warn('Failed to read whether the session is lost', e)
            return False

    @staticmethod
    async def _is_guest_page(page: Page) -> bool:
        """
        Return True if the page rendered is the logged out one

        A cookie sitting in the jar does not mean LinkedIn honoured it, so the rendered
        page is what tells authenticated from guest apart: no signed in navigation, and
        either a logged out marker or a sign in path. Only the path counts, never a query
        string that names a sign in path as where to go next.

        :param page: Page
        :return: bool
        """

        try:
            is_guest = await run_script(
                page,
                """([appShell, guestMarkers, onSignInPath]) =>
                    !document.querySelector(appShell) &&
                    (onSignInPath || !!document.querySelector(guestMarkers))
                """,
                [Selectors.appShell, Selectors.guestMarkers, is_sign_in_path(page.url)],
            )
        except BROWSER_ERRORS:
            return False

        return bool(is_guest)

    @staticmethod
    async def _get_response_status(page: Page) -> int | None:
        """
        Return the HTTP status of the document the browser is showing

        The navigation timing entry survives on Chrome's own error page and still reports
        the status of the response that produced it, which is what makes a throttled reply
        recognisable: LinkedIn sends the 429 with an empty body, so by the time the page is
        on screen there is no LinkedIn document left to read it from.

        :param page: Page
        :return: int the status, or None if it cannot be read
        """

        try:
            status = await run_script(
                page,
                """() => {
                    const navigation = performance.getEntriesByType('navigation')[0];

                    return navigation && navigation.responseStatus !== undefined ?
                        navigation.responseStatus : null;
                }""",
            )
        except BROWSER_ERRORS:
            return None

        if status is None:
            return None

        try:
            return as_int(status, 'responseStatus')
        except PageAnswerError as e:
            warn('Failed to read the status of the page', e)
            return None

    @staticmethod
    async def _is_throttled(page: Page) -> bool:
        """
        Return True if the page on screen is LinkedIn refusing to serve a run going too fast
        :param page: Page
        :return: bool
        """

        return await AuthenticatedStrategy._get_response_status(page) == THROTTLED_STATUS

    @staticmethod
    async def _count_throttled_resources(page: Page) -> tuple[float, int] | None:
        """
        Return which document is on screen and how many of its requests LinkedIn has refused

        A navigation is not the only thing that gets throttled, and it is not even the common
        case: job details are fetched by the page rather than navigated to, so a 429 there
        never reaches `_is_throttled` and surfaces only as details that never loaded. The
        status of those fetches survives on their resource timing entries, which LinkedIn
        serves same origin, so the refusal is readable after the fact.

        The count means nothing without knowing which document made it, since the buffer
        belongs to the document and goes away with it. `performance.timeOrigin` is set when
        the document is created and needs no CDP to read, so it names the document the
        reading came from.

        :param page: Page
        :return: tuple the document's time origin and the count, or None if the buffer could
                 not be read - which is not the same as a count of zero, and must not be
                 taken for one
        """

        try:
            reading = await run_script(
                page,
                """(status) => [
                    performance.timeOrigin,
                    performance.getEntriesByType('resource')
                        .filter(e => e.responseStatus === status).length,
                ]""",
                THROTTLED_STATUS,
            )
        except BROWSER_ERRORS:
            # Also what a document being replaced answers, the same as a buffer that could
            # not be read
            return None

        try:
            return read_throttle_reading(reading)
        except PageAnswerError as e:
            warn('Failed to read the pace LinkedIn allows', e)
            return None

    @staticmethod
    def _require_open(page: Page) -> None:
        """
        End the query when its page has closed, as it does when the browser exits
        :param page: Page
        :return: None
        :raises BrowserClosedError: when the page has closed
        """

        if page.is_closed():
            raise BrowserClosedError('The browser closed, the query cannot go on')

    @staticmethod
    async def _widen_resource_timings(page: Page) -> None:
        """
        Let the document remember more than the first 250 requests it made
        :param page: Page
        :return: None
        """

        try:
            await run_script(
                page,
                '(size) => performance.setResourceTimingBufferSize(size)',
                RESOURCE_TIMING_BUFFER_SIZE,
            )
        except BROWSER_ERRORS:
            pass

    def _slow_down(self, tag: str) -> None:
        """
        Report a refusal to the pacer, saying so when it makes the run slower

        This is the line an operator needs without turning debug logging on: it is the run
        announcing that it has been told to ask for less, well before the backoff has to
        rescue a page.

        :param tag: str
        :return: None
        """

        pacer = self.scraper.pacer
        before = pacer.delay
        after = pacer.throttled()

        if after > before:
            warn(
                tag, f'LinkedIn is throttling this run, slowing to {round(after, 2)}s between jobs'
            )

    def _speed_up(self, tag: str) -> None:
        """
        Report a unit of work nobody refused, saying so when it makes the run faster
        :param tag: str
        :return: None
        """

        pacer = self.scraper.pacer
        before = pacer.delay
        after = pacer.clean()

        if after < before:
            info(tag, f'No refusals for a while, easing to {round(after, 2)}s between jobs')

    def _record_pace(self, metrics: EventMetrics) -> None:
        """
        Copy the state of the pacer onto the metrics about to be reported

        The pacer is per scraper and the metrics per location, so these two read as what this
        location saw of a limit that is really the whole account's.

        :param metrics: EventMetrics
        :return: None
        """

        metrics.throttled = self.scraper.pacer.throttled_count
        metrics.pace = round(self.scraper.pacer.delay, 2)

    async def _observe_resources(
        self, page: Page, tag: str, baseline: tuple[float, int] | None
    ) -> ResourceReading:
        """
        Pace the run from what the document's requests came back with

        The buffer is cumulative over the life of a document, so what matters is how it grew
        since it was last read, and only within the one document. A reading from another
        document is a new baseline and not a verdict on anything - which the count on its own
        cannot say, because a fresh document reports zero and a baseline of zero makes that
        indistinguishable from work nobody refused. Comparing the time origins settles it.

        :param page: Page
        :param tag: str
        :param baseline: tuple the previous reading, or None if there has not been one
        :return: ResourceReading the reading to compare the next one against, and whether
                 LinkedIn refused a request since the baseline, None when nothing can be said
        """

        reading = await AuthenticatedStrategy._count_throttled_resources(page)

        if reading is None:
            return ResourceReading(baseline, None)

        if baseline is None or reading[0] != baseline[0]:
            return ResourceReading(reading, None)

        if reading[1] < baseline[1]:
            # The same document holding fewer entries than before has cleared its own buffer,
            # which says as little about how the run is going as a document swap does
            return ResourceReading(reading, None)

        if reading[1] > baseline[1]:
            self._slow_down(tag)
            return ResourceReading(reading, True)

        self._speed_up(tag)
        return ResourceReading(reading, False)

    @staticmethod
    async def _wait_for_session(page: Page, timeout: float = SESSION_WAIT_TIMEOUT) -> str | None:
        """
        Poll until the browser holds a session cookie

        A navigation returns as soon as its response starts to arrive, before the response
        that carries the cookie has been processed.

        :param page: Page
        :param timeout: float
        :return: str
        """

        deadline = Deadline(timeout)

        while not deadline.is_past():
            li_at = await get_session_cookie(page)

            if li_at:
                return li_at

            await asyncio.sleep(POLL_INTERVAL)

        return None

    @staticmethod
    async def _recover_session(page: Page, tag: str) -> str | None:
        """
        Let LinkedIn reissue the session cookie from its remember me cookie

        Requesting an authenticated route with `li_rm` present is enough: LinkedIn mints a
        fresh session with no interaction at all, which is the same mechanism behind the
        account offered on its sign in page. The bare home page does not trigger it.

        :param page: Page
        :param tag: str
        :return: str the reissued session cookie, or None
        :raises BROWSER_ERRORS: when the feed could not be opened
        """

        info(tag, 'Asking LinkedIn to issue a session from the remember me cookie')

        try:
            await navigate(page, FEED_URL)

        except BROWSER_ERRORS:
            # The previous page stays on screen, and it says nothing about the credentials:
            # the caller is the one that knows to skip rather than judge the session
            AuthenticatedStrategy._require_open(page)
            raise

        li_at = await AuthenticatedStrategy._wait_for_session(page)

        if li_at:
            info(tag, 'Session issued by LinkedIn')
        else:
            # Not worth a warning on its own: the caller decides how bad this is, depending
            # on whether a supplied cookie can still carry the run
            debug(tag, 'LinkedIn did not issue a session')

        return li_at

    @staticmethod
    async def _authenticate(page: Page, tag: str, has_profile: bool) -> bool:
        """
        Get a session into the browser, by having one issued when that is possible

        Two credentials can be supplied, and they are not equivalent. The remember me pair
        is asked for a session, so the run starts on one LinkedIn has just minted; a bare
        `li_at` is handed over as is, and nothing can renew it once LinkedIn retires it. A
        persistent profile carries the pair on its own after an interactive sign in, which
        is why both paths end up at the same reissue.

        :param page: Page
        :param tag: str
        :param has_profile: bool whether a persistent profile is in use
        :return: bool
        :raises BROWSER_ERRORS: when the feed could not be opened to have a session issued
        """

        has_remember_me = bool(await get_cookie(page, REMEMBER_COOKIE_NAME))

        # A profile that signed in interactively holds its own pair, and it is bound to the
        # browser id in that same profile: a supplied pair must not overwrite it
        if not has_remember_me:
            if Config.LI_RM_COOKIE and Config.LI_BCOOKIE:
                info(tag, 'Setting remember me cookies')
                has_remember_me = await set_remember_me_cookies(
                    page, Config.LI_RM_COOKIE, Config.LI_BCOOKIE
                )
            elif Config.LI_RM_COOKIE or Config.LI_BCOOKIE:
                warn(
                    tag,
                    'LI_RM_COOKIE and LI_BCOOKIE only work as a pair, ignoring the one supplied',
                )

        if has_remember_me:
            if await AuthenticatedStrategy._recover_session(page, tag):
                return True

            # Saying this out loud matters: the halves are valid looking on their own, so a
            # mismatched pair looks exactly like a missing one from the outside
            warn(
                tag,
                'LinkedIn refused the remember me cookie. It only works as the pair it was '
                'issued as, li_rm together with the bcookie from that same browser: halves '
                'taken from different browsers are refused, as is either half alone',
            )

        if not Config.LI_AT_COOKIE:
            if has_remember_me:
                error(
                    tag,
                    'No session: the remember me cookie was refused and there is no '
                    'LI_AT_COOKIE to fall back on',
                    exc_info=False,
                )
            else:
                error(tag, missing_session_message(), exc_info=False)
            return False

        if has_profile:
            # A profile seeded by injecting a session cookie never receives the remember me
            # pair, so it cannot have a retired session replaced
            warn(
                tag,
                'Falling back to the supplied session cookie, which cannot be renewed. Supply '
                'LI_RM_COOKIE with LI_BCOOKIE, or sign in once with '
                'linkedin-jobs-scraper login, to make the session recover on its own',
            )

        info(tag, 'Setting authentication cookie')

        return await set_session_cookie(page, Config.LI_AT_COOKIE)

    async def _require_session(self, page: Page, tag: str, has_profile: bool) -> bool:
        """
        Authenticate before the first page, aborting the run when nothing can

        A browser that starts without a session and gets none from what was supplied - an
        empty or expired profile, no cookie, or a cookie LinkedIn refused - has nothing to
        scrape with, and every other location would end the same way. That is reported like
        any other session that cannot be rebuilt: `INVALID_SESSION`, then
        `InvalidCookieException`. A browser that ended up off LinkedIn, on an error page such
        as a throttled feed, got no answer about the credentials, so the location is skipped.

        :param page: Page
        :param tag: str
        :param has_profile: bool whether a persistent profile is in use
        :return: bool False when LinkedIn gave no answer about the credentials
        """

        try:
            if await AuthenticatedStrategy._authenticate(page, tag, has_profile):
                return True
        except BROWSER_ERRORS as e:
            warn(tag, 'Failed to open the feed, so nothing can be said about the session, skip', e)
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        if not await is_on_linkedin(page):
            warn(tag, 'The page did not load, so nothing can be said about the session, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        await self.emit(Events.INVALID_SESSION)

        raise InvalidCookieException(
            'No usable session: the browser holds none and none could be established from the '
            'credentials available. Check the documentation on how to sign in.'
        )

    @staticmethod
    async def _wait_for_container(page: Page, timeout: float = CONTAINER_WAIT_TIMEOUT) -> bool:
        """
        Wait for the results page to render: a job card, a card of the results column whatever
        its key, or the results count of a search that matched nothing
        :param page: Page
        :param timeout: float
        :return: bool
        """

        deadline = Deadline(timeout)

        while not deadline.is_past():
            try:
                rendered = bool(
                    await run_script(
                        page,
                        '(selector) => !!document.querySelector(selector)',
                        f'{Selectors.job_cards}, {Selectors.result_cards}',
                        deadline.script_timeout(),
                    )
                    or await run_script(
                        page, RESULTS_TOTAL_TEXT_SCRIPT, timeout=deadline.script_timeout()
                    )
                )
            except BROWSER_ERRORS:
                # The document is being replaced
                rendered = False

            if rendered:
                return True

            await asyncio.sleep(POLL_INTERVAL)

        return False

    @staticmethod
    async def _has_results(page: Page, results_wait: Callable[[Page], Awaitable[bool]]) -> bool:
        """
        Wait for a page of results, giving up at once on a session LinkedIn has cleared
        :param page: Page
        :param results_wait: callable returning whether the results rendered
        :return: bool
        """

        # A cleared cookie is a refusal on its own, and waiting the whole container timeout
        # out on a page that cannot render one only delays saying so
        return await AuthenticatedStrategy._is_authenticated_session(page) and await results_wait(
            page
        )

    async def _open_and_wait(
        self, page: Page, tag: str, url: str, wait: Callable[[Page], Awaitable[bool]]
    ) -> bool:
        """
        Open a url and wait for its page, asking again while LinkedIn answers with a throttle

        A 429 is not a verdict on anything - not on the session, not on the selectors - and
        it is the one failure that time alone fixes, so it is the one failure worth sitting
        through. Every other outcome is handed straight back to the caller, which knows what
        an unrendered page means where it stands.

        :param page: Page
        :param tag: str
        :param url: str
        :param wait: callable taking the page and returning whether the page arrived
        :return: bool
        """

        for delay in (0, *THROTTLE_BACKOFF_DELAYS):
            if delay:
                waited = jittered_backoff(delay)
                warn(
                    tag,
                    f'LinkedIn is throttling this run (HTTP {THROTTLED_STATUS}), '
                    f'waiting {round(waited, 1)}s before asking again',
                )
                await asyncio.sleep(waited)

            info(tag, f'Opening {url}')

            try:
                await navigate(page, url)
            except BROWSER_ERRORS as e:
                AuthenticatedStrategy._require_open(page)
                warn(tag, 'Failed to open the page', e)
                return False

            await asyncio.sleep(self.scraper.pacer.delay)

            if await wait(page):
                await AuthenticatedStrategy._widen_resource_timings(page)

                # A page that arrived is deliberately not reported as clean work. The unit the
                # pacer eases on is a job, and there are far more jobs than navigations, so
                # counting these too would quietly shorten the run of clean work that easing
                # has to be earned by.
                return True

            if not await AuthenticatedStrategy._is_throttled(page):
                return False

            # One report per refused attempt, so the pacer and the backoff count the same
            # events: the backoff waits this one out, the pacer makes the next one less likely
            self._slow_down(tag)

        warn(
            tag,
            f'LinkedIn kept throttling this run after {len(THROTTLE_BACKOFF_DELAYS)} waits. '
            f'Raise slow_mo to ask for less',
        )

        return False

    async def _open_results(
        self,
        page: Page,
        tag: str,
        search_url: str,
        has_profile: bool,
        results_wait: Callable[[Page], Awaitable[bool]] = _wait_for_container,
    ) -> bool:
        """
        Open a page of results, authenticating once more if LinkedIn refuses

        A refusal here is not a verdict on what the caller supplied. LinkedIn refuses in two
        ways - clearing the session cookie, or leaving it in the jar and serving the logged
        out page - and in both a persistent profile holding a retired cookie would keep
        winning over the fresh credentials the caller just supplied, since the jar is
        consulted first. So the jar is emptied of its session and the credentials get one
        chance to produce another.

        This is the whole session recovery ladder: once the refused session is deleted,
        `_require_session` gets the credentials, and when none produces a session it emits
        `INVALID_SESSION` and aborts the run, as it does for a run that never had one. A
        session that comes out of them but is refused again ends the same way here.

        :param page: Page
        :param tag: str
        :param search_url: str
        :param has_profile: bool
        :param results_wait: callable returning whether the results rendered, on the first
            open and on the one after authenticating again
        :return: bool True if the results list rendered
        """

        async def has_results(p: Page) -> bool:
            return await AuthenticatedStrategy._has_results(p, results_wait)

        if await self._open_and_wait(page, tag, search_url, has_results):
            return True

        # Distinguish the two, because "no jobs found" on its own sends debugging in the
        # wrong direction
        if await AuthenticatedStrategy._is_authenticated_session(
            page
        ) and not await AuthenticatedStrategy._is_guest_page(page):
            warn(tag, 'The results page never rendered a job card or a results count, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        # A page that never arrived is not a refusal, and its empty cookie jar is not a
        # verdict on the session. Throttling that outlasted every wait lands here, and
        # re-authenticating over it would spend a good credential to no purpose.
        if not await is_on_linkedin(page):
            warn(tag, 'The page did not load, so nothing can be said about the session, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        warn(
            tag,
            'LinkedIn refused the session: it was retired, or the requests are being '
            'throttled. Authenticating again',
        )

        await delete_session_cookie(page)

        # The cookies are read as the document on screen would be sent them, and the refusal
        # may have redirected it anywhere
        await navigate(page, HOME_URL)
        await asyncio.sleep(self.scraper.pacer.delay)

        if not await wait_for_linkedin(page):
            warn(
                tag,
                'The browser never landed back on LinkedIn, so no credential can be injected, skip',
            )
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        if not await self._require_session(page, tag, has_profile):
            return False

        if await self._open_and_wait(page, tag, search_url, results_wait):
            return True

        if not await AuthenticatedStrategy._is_session_lost(page):
            # A session LinkedIn accepted but a page it would not render, or a page that
            # never arrived at all: throttling looks exactly like both, and neither is worth
            # aborting the whole run for
            warn(tag, 'Still no results after authenticating again, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        await self.emit(Events.INVALID_SESSION)

        raise InvalidCookieException(
            'LinkedIn refused every session available and would not issue another. Check the '
            'documentation on how to obtain a valid session cookie.'
        )

    @staticmethod
    async def _describe_page(page: Page) -> str:
        """
        Summarize what the browser is actually showing

        Several very different failures look alike from the outside - a guest page, a
        checkpoint, an empty result set, a load that never finished - so a failure worth
        reporting is worth describing.

        :param page: Page
        :return: str
        """

        try:
            state = await run_script(
                page,
                r"""([appShell, guestMarkers, jobCards]) => {
                    const text = (document.body && document.body.innerText || '')
                        .replace(/[\n\r\t ]+/g, ' ')
                        .trim();

                    const navigation = performance.getEntriesByType('navigation')[0];

                    return {
                        readyState: document.readyState,
                        status: navigation && navigation.responseStatus !== undefined ?
                            navigation.responseStatus : null,
                        url: window.location.href,
                        title: document.title,
                        shell: !!document.querySelector(appShell),
                        guest: !!document.querySelector(guestMarkers),
                        cards: document.querySelectorAll(jobCards).length,
                        text: text.slice(0, 220),
                    };
                }""",
                [Selectors.appShell, Selectors.guestMarkers, Selectors.job_cards],
            )
        except BROWSER_ERRORS as e:
            return (
                f'page state unavailable ({str(e).splitlines()[0] if str(e) else type(e).__name__})'
            )

        # Only printed, so the values are shown whatever they are
        try:
            state = as_mapping(state, 'page state')
            return (
                f'status={read_value(state, "status")} '
                f'readyState={read_value(state, "readyState")} '
                f'shell={read_value(state, "shell")} guest={read_value(state, "guest")} '
                f'cards={read_value(state, "cards")} title={read_value(state, "title")!r} '
                f'url={read_value(state, "url")} text={read_value(state, "text")!r}'
            )
        except PageAnswerError as e:
            return f'page state unreadable ({e})'

    async def _emit_begin(
        self, page: Page, tag: str, location: str, resolved_location: str
    ) -> ResultsTotal:
        """
        Emit the BEGIN event carrying LinkedIn's total result count

        Fired once per query/location, before the pagination loop delivers any job. A count
        that cannot be read is reported as None rather than aborting the run.

        :param page: Page
        :param tag: str
        :param location: str the location the search was asked for
        :param resolved_location: str
        :return: ResultsTotal the total reported, None when it could not be read, and whether
            LinkedIn capped it (as in '99+ results')
        """

        try:
            answer = await run_script(page, RESULTS_TOTAL_TEXT_SCRIPT) or ''
        except BROWSER_ERRORS:
            answer = ''

        text = as_str(answer, 'results count')
        total = parse_results_total(text)
        debug(tag, f'Total results reported by LinkedIn: {text!r}')
        await self.emit(
            Events.BEGIN,
            EventBegin(
                total=total.total,
                total_capped=total.capped,
                location=location,
                resolved_location=resolved_location,
            ),
        )

        return total

    @staticmethod
    async def _get_job_ids(page: Page, timeout: float = SCRIPT_TIMEOUT) -> list[str] | None:
        """
        Return the ids of every job card on the page, in display order
        :param page: Page
        :param timeout: float seconds the page has to answer
        :return: list, or None when the page could not be read
        """

        try:
            job_ids = await run_script(page, GET_JOB_IDS_SCRIPT, JOB_CARD_KEY_PREFIX, timeout)
        except BROWSER_ERRORS:
            return None

        return as_texts(job_ids, 'job ids')

    @staticmethod
    async def _wait_for_stable_job_ids(
        page: Page,
        timeout: float = LIST_SETTLE_TIMEOUT,
        quiet_period: float = LIST_SETTLE_QUIET_PERIOD,
    ) -> list[str] | None:
        """
        Return the ids of the job cards once their set has stopped changing

        A page renders all its cards at once, but they are streamed in, so a read taken
        while the stream is still arriving sees a part of the page. A full batch held still
        for the quiet period is believed; short of that only the timeout can tell a page
        still arriving from the last page of results, which genuinely holds fewer.

        :param page: Page
        :param timeout: float
        :param quiet_period: float how long the set has to hold still to count as settled
        :return: list, or None when no read succeeded before the timeout
        """

        deadline = Deadline(timeout)
        job_ids: list[str] | None = None
        changed_at = monotonic()

        while not deadline.is_past():
            current = await AuthenticatedStrategy._get_job_ids(page, deadline.script_timeout())

            # A failed read says nothing about the cards, so the last reading stands
            if current is None:
                await asyncio.sleep(POLL_INTERVAL)
                continue

            if current and current == job_ids:
                if monotonic() - changed_at >= quiet_period and len(current) >= PAGINATION_SIZE:
                    return job_ids
            else:
                changed_at = monotonic()
                job_ids = current

            await asyncio.sleep(POLL_INTERVAL)

        # A short list here is the last page of results, an empty one a page holding none,
        # and None a list that could not be read: all are the caller's to report
        return job_ids

    @staticmethod
    async def _read_job_ids(page: Page, tag: str) -> list[str] | None:
        """
        Read the job ids of the page on screen, reporting a list that could not be read
        :param page: Page
        :param tag: str
        :return: list, or None when the list could not be read
        """

        job_ids = await AuthenticatedStrategy._wait_for_stable_job_ids(page)

        if job_ids is None:
            warn(tag, 'The job list could not be read, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))

        return job_ids

    @staticmethod
    async def _require_readable_cards(
        page: Page, tag: str, job_ids: list[str] | None, pagination_index: int, total: int | None
    ) -> None:
        """
        Fail the run when a results page shows jobs yet none of their ids could be read

        Job ids come from one key on each card. Without this, a page whose cards dropped that key
        reads as a search that matched nothing, and the run ends cleanly with no result. Only a
        signed-in LinkedIn page that was not throttled is judged: anywhere else an empty list is
        what the page holds.

        :param page: Page
        :param tag: str
        :param job_ids: list[str] | None the ids read, None when the list could not be read
        :param pagination_index: int
        :param total: int | None the total the search reported, None when it could not be read
        :return: None
        :raises PageStructureError: when no id was read and the results column holds cards, or
            the first page reported results
        """

        if job_ids != []:
            return

        # A page past the end of the results reports the total of the whole search, so the
        # total speaks for the first page only
        reported_results = pagination_index == 0 and total is not None and total > 0

        try:
            has_cards = bool(
                await run_script(
                    page, '(selector) => !!document.querySelector(selector)', Selectors.result_cards
                )
            )
        except BROWSER_ERRORS:
            has_cards = False

        if not has_cards and not reported_results:
            return

        if (
            not await is_on_linkedin(page)
            or await AuthenticatedStrategy._is_session_lost(page)
            or await AuthenticatedStrategy._is_guest_page(page)
            or await AuthenticatedStrategy._is_throttled(page)
        ):
            return

        debug(tag, await AuthenticatedStrategy._describe_page(page))
        raise PageStructureError(
            f'{PAGE_STRUCTURE_MESSAGE}: the results page shows jobs but no job id could be read'
        )

    @staticmethod
    def _ends_results(tag: str, progress: RunProgress, job_ids: list[str]) -> bool:
        """
        Whether the page holds no job not already seen, which ends the results
        :param tag: str
        :param progress: RunProgress
        :param job_ids: list
        :return: bool
        """

        if progress.is_exhausted(job_ids):
            info(tag, 'No new jobs on this page, results exhausted')
            return True

        return False

    @staticmethod
    async def _load_job_card(
        page: Page, job_id: str, timeout: float = 5
    ) -> Rendered | CardNotRendered:
        """
        Wait for the card of a job to be on the page, scrolling it into view

        A card that is not on the page at all is a different answer from one that fails to
        load, and the caller is told so: LinkedIn may re-render the list while the loop walks
        it, and an id read from a render that no longer exists is not a job that failed.

        :param page: Page
        :param job_id: str
        :param timeout: float
        :return: Rendered | CardNotRendered
        """

        deadline = Deadline(timeout)
        missing_since: float | None = None
        is_gone = False

        while not deadline.is_past():
            try:
                state = await run_script(
                    page,
                    """(selector) => {
                        const card = document.querySelector(selector);

                        if (!card) {
                            return 'missing';
                        }

                        card.scrollIntoView({block: 'center'});
                        return card.querySelector('p') ? 'rendered' : 'pending';
                    }""",
                    get_job_card_selector(job_id),
                    deadline.script_timeout(),
                )
            except BROWSER_ERRORS:
                # The document is being replaced
                state = None

            if state == 'rendered':
                return {'success': True}

            if state == 'missing':
                if missing_since is None:
                    missing_since = monotonic()

                if monotonic() - missing_since >= MISSING_ITEM_GRACE:
                    is_gone = True
                    break
            else:
                missing_since = None

            await asyncio.sleep(FAST_POLL_INTERVAL)

        if is_gone:
            return {
                'success': False,
                'missing': True,
                'error': f'Job {job_id} is no longer in the results list',
            }

        return {
            'success': False,
            'missing': False,
            'error': f'Timeout on rendering job card {job_id}',
        }

    @staticmethod
    async def _read_job_details(
        page: Page, job_id: str, timeout: float = 5
    ) -> RawJobDetails | None:
        """
        Wait for the job's detail components and read their raw pieces, on the search panel
        and on the single job page alike.

        The components stream in: "About the job" first renders as an empty placeholder, and
        "About the company" may follow later still, and so may the people one can reach out to,
        whose slot is a skeleton until it is filled or emptied. The details are read once the
        description and the company section hold text and the people slot has settled; when the
        wait runs out before that, the latest read holding a description is returned as it is,
        its `people_settled` telling whether the slot had settled.

        :param page: Page
        :param job_id: str
        :param timeout: float seconds
        :return: the raw details, or None when the description never rendered
        """

        deadline = Deadline(timeout)
        partial = None

        while not deadline.is_past():
            try:
                answer = await run_script(
                    page, READ_JOB_DETAILS_SCRIPT, job_id, deadline.script_timeout()
                )
            except BROWSER_ERRORS:
                answer = None

            raw = read_job_details(answer) if answer else None

            if raw and raw['top_texts'] and parse_job_details(raw, datetime.now()).description:
                company_rendered = any(text.strip() for text in raw['company_texts'])
                if company_rendered and raw['people_settled']:
                    return raw
                partial = raw

            await asyncio.sleep(FAST_POLL_INTERVAL)

        return partial

    @staticmethod
    async def _wait_for_job_items(
        page: Page, tag: str, timeout: float = CONTAINER_WAIT_TIMEOUT
    ) -> bool:
        """
        Wait for the page to hold at least one job card

        The wait has to tolerate a full page load, not just a client side list update: the
        results are replaced from scratch, so for a while the page holds neither the old
        cards nor the new ones.

        :param page: Page
        :param tag: str
        :param timeout: float
        :return: bool
        """

        deadline = Deadline(timeout)

        debug(tag, 'Waiting for new jobs to load')

        while not deadline.is_past():
            try:
                cards = await run_script(
                    page,
                    '(selector) => document.querySelectorAll(selector).length',
                    Selectors.job_cards,
                    deadline.script_timeout(),
                )
            except BROWSER_ERRORS:
                # The document is replaced while the next page loads
                cards = None

            if cards:
                debug(
                    tag,
                    f'Next page rendered {cards} cards in {round(timeout - deadline.remaining(), 2)}s',
                )
                return True

            await asyncio.sleep(FAST_POLL_INTERVAL)

        return False

    async def _paginate(self, page: Page, url: str, tag: str) -> Rendered | Failure:
        """
        Open the next page of results and wait for its list to be rendered

        :param page: Page
        :param url: str the page to open, carrying its own `start` offset
        :param tag: str
        :return: Rendered | Failure
        """

        async def has_items(p: Page) -> bool:
            return await AuthenticatedStrategy._wait_for_job_items(p, tag)

        if await self._open_and_wait(page, tag, url, has_items):
            return {'success': True}

        return {
            'success': False,
            'error': f'Timeout on pagination: no job card in '
            f'{CONTAINER_WAIT_TIMEOUT}s. {await AuthenticatedStrategy._describe_page(page)}',
        }

    async def _open_next_page(self, page: Page, url: str, tag: str) -> Rendered | Failure:
        """
        Open the next page of results, once more when it does not render and is not throttled

        :param page: Page
        :param url: str the page to open, carrying its own `start` offset
        :param tag: str
        :return: Rendered | Failure
        """

        paginate_result = await self._paginate(page, url, tag)

        # The next page does not always render on the first attempt, and giving up there
        # costs every result past the first page. A throttled one is the exception: the
        # backoff has already waited it out for as long as it is going to, so asking
        # again two seconds later only buys the same wait a second time.
        if not paginate_result['success'] and not await AuthenticatedStrategy._is_throttled(page):
            warn(tag, 'Pagination failed, retrying', paginate_result['error'])
            await asyncio.sleep(PAGINATION_RETRY_DELAY)
            paginate_result = await self._paginate(page, url, tag)

        return paginate_result

    @staticmethod
    async def _accept_cookies(page: Page, tag: str) -> None:
        """
        Accept cookies
        :param page: Page
        :param tag: str
        :return:
        """

        try:
            await run_script(
                page,
                """() => {
                    const buttons = Array.from(document.querySelectorAll('button'));
                    const cookieButton = buttons.find(e => e.innerText.includes('Accept cookies'));

                    if (cookieButton) {
                        cookieButton.click();
                    }
                }""",
            )
        except BROWSER_ERRORS:
            debug(tag, 'Failed to accept cookies')

    @staticmethod
    async def _dismiss_global_alert(page: Page, tag: str) -> None:
        """
        Dismiss the global alert banner (terms and data use notices)

        The banner is matched by selector and not by button text, so dismissing it does
        not depend on the browser locale.

        :param page: Page
        :param tag: str
        :return:
        """

        try:
            await run_script(
                page,
                """(selector) => {
                    const dismissButton = document.querySelector(selector);

                    if (dismissButton) {
                        dismissButton.click();
                    }
                }""",
                Selectors.globalAlertDismissBtn,
            )
        except BROWSER_ERRORS:
            debug(tag, 'Failed to dismiss global alert')

    @staticmethod
    async def _close_chat_panel(page: Page, tag: str) -> None:
        """
        Close chat panel
        :param page: Page
        :param tag: str
        :return:
        """

        try:
            await run_script(
                page,
                """(selector) => {
                    const div = document.querySelector(selector);
                    if (div) {
                        div.style.display = "none";
                    }
                }""",
                Selectors.chatPanel,
            )
        except BROWSER_ERRORS:
            debug(tag, 'Failed to close chat panel')

    @staticmethod
    async def _is_dialog_open(page: Page, timeout: float) -> bool:
        """
        Whether a modal is open on the page
        :param page: Page
        :param timeout: float seconds the page has to answer
        :return: bool
        """

        return await run_script(page, DIALOG_OPEN_SCRIPT, DIALOG_SELECTOR, timeout) is True

    @staticmethod
    async def _dismiss_dialog(tag: str, page: Page) -> None:
        """
        Close the modal a server-action apply button opens, which would cover the next card

        React mounts it after the answer arrives, so it is waited for, briefly: an answer that
        opens no modal is no failure. It costs nothing but a warning when it does not go.

        :param tag: str
        :param page: Page
        :return: None
        """

        try:
            deadline = Deadline(DIALOG_TIMEOUT)
            while not await AuthenticatedStrategy._is_dialog_open(page, deadline.script_timeout()):
                if deadline.is_past():
                    return
                await asyncio.sleep(POLL_INTERVAL)

            debug(tag, 'Dismissing the modal of the apply button')
            await page.keyboard.press('Escape')

            deadline = Deadline(DIALOG_TIMEOUT)
            while await AuthenticatedStrategy._is_dialog_open(page, deadline.script_timeout()):
                if deadline.is_past():
                    warn(tag, 'Failed to dismiss the modal of the apply button: Timeout')
                    return
                await asyncio.sleep(POLL_INTERVAL)
        except BROWSER_ERRORS as e:
            warn(tag, 'Failed to dismiss the modal of the apply button', e)

    @staticmethod
    async def _close_tabs(tag: str, tabs: list[Page]) -> None:
        """
        Close the tabs the apply button opened; one that fails to close is left behind
        :param tag: str
        :param tabs: list[Page]
        :return: None
        """

        for tab in tabs:
            try:
                await tab.close()
            except BROWSER_ERRORS as e:
                debug(tag, 'Failed to close a tab of the apply button', e)

    @staticmethod
    async def _read_apply_link(
        tag: str,
        page: Page,
        popups: list[Page],
        navigations: list[Response],
        deadline: Deadline,
    ) -> ApplyLinkFound | Failure:
        """
        Click the apply button and wait for the apply site: in the answer to the navigation
        request the click makes, or as the url of the tab it opens
        :param tag: str
        :param page: Page
        :param popups: list[Page] the tabs the click opens, as they open
        :param navigations: list[Response] the answers to its navigation requests, as they arrive
        :param deadline: Deadline
        :return: ApplyLinkFound | Failure
        """

        source_url = page.url
        apply_button = page.locator(Selectors.applyBtn)

        if await apply_button.count() == 0:
            # A closed posting has none: no warning, since nothing went wrong
            debug(tag, 'No apply button found')
            return {'success': False, 'error': 'No apply button'}

        # A trusted click: some buttons answer a scripted one with nothing. A timeout of 0
        # would be none at all.
        await apply_button.first.click(timeout=deadline.script_timeout() * 1000)

        debug(tag, 'Try extracting apply link')
        answers_read = 0

        # What arrived while the click took up the deadline is still looked at once
        while True:
            while answers_read < len(navigations):
                response = navigations[answers_read]
                answers_read += 1
                try:
                    body = await asyncio.wait_for(response.text(), deadline.script_timeout())
                except BROWSER_ERRORS as e:
                    debug(tag, 'Failed to read the answer of the apply button', e)
                    continue
                apply_link = parse_navigation_apply_link(body)
                if apply_link:
                    return {'success': True, 'apply_link': apply_link}

            for popup in popups:
                # A tab can show about:blank, or the page it was opened from, before it goes
                # where the button sends it
                if popup.url not in ('', 'about:blank', source_url):
                    apply_link = decode_safety_redirect(popup.url) or popup.url
                    return {'success': True, 'apply_link': apply_link}

            if deadline.is_past():
                break
            await asyncio.sleep(POLL_INTERVAL)

        if popups:
            error = 'Timeout'
        elif navigations:
            error = 'No apply link in navigation response'
        else:
            error = 'No tab'
        warn(tag, 'Failed to extract apply link:', error)
        return {'success': False, 'error': error}

    @staticmethod
    async def _extract_apply_link(
        tag: str, page: Page, timeout: float = 4
    ) -> ApplyLinkFound | Failure:
        """
        Click the apply button and read the apply site it leads to

        A button that is a link opens the site in a new tab, which is read. Every tab the click
        opens is closed. A server-action button asks LinkedIn where to go and opens a modal
        instead; the answer is read as it passes, and the modal dismissed, never confirmed.

        :param tag: str
        :param page: Page the results or single job page, left on screen
        :param timeout: float seconds for the apply site to be known
        :return: ApplyLinkFound | Failure
        """

        # Only a tab this click opens is read: any other tab may be the user's own
        popups: list[Page] = []
        navigations: list[Response] = []

        # Functions rather than list.append: Playwright stores its wrapper on the listener
        def on_popup(popup: Page) -> None:
            popups.append(popup)

        def on_response(response: Response) -> None:
            if response.status == 200 and urlsplit(response.url).path.endswith(
                NAVIGATION_ACTION_PATH
            ):
                navigations.append(response)

        page.on('popup', on_popup)
        page.on('response', on_response)

        try:
            debug(tag, 'Evaluating selectors', [Selectors.applyBtn])
            try:
                result = await AuthenticatedStrategy._read_apply_link(
                    tag, page, popups, navigations, Deadline(timeout)
                )
            except BROWSER_ERRORS as e:
                # It costs the apply link, not the job
                warn(tag, 'Failed to extract apply link', e)
                result = {'success': False, 'error': str(e)}

            # Read or not, a tab the click opened is not left open
            await AuthenticatedStrategy._close_tabs(tag, popups)

            if navigations:
                await AuthenticatedStrategy._dismiss_dialog(tag, page)

            return result
        finally:
            page.remove_listener('popup', on_popup)
            page.remove_listener('response', on_response)

    @staticmethod
    async def _resolve_apply_link(tag: str, page: Page, details: JobDetails) -> str:
        """
        The off-site application URL of an external job: the target of its apply anchor when
        it has one, otherwise where its apply button leads, read from LinkedIn's answer to a
        server-action button or from the tab the button opens. Easy Apply has none.
        :param tag: str
        :param page: Page
        :param details: JobDetails
        :return: str
        """

        if details.is_easy_apply or details.apply_link:
            return details.apply_link

        apply_link_result = await AuthenticatedStrategy._extract_apply_link(tag, page)
        return apply_link_result['apply_link'] if apply_link_result['success'] else ''

    @staticmethod
    async def _wait_for_single_job(
        page: Page, job_id: str, timeout: float
    ) -> SingleJobState | None:
        """
        Wait for the single job page to settle on the job's details or on its "job not found"
        message
        :param page: Page
        :param job_id: str
        :param timeout: float seconds; 0 reads the page once
        :return: 'details', 'not-found', or None on timeout
        """

        deadline = Deadline(timeout)

        while True:
            try:
                answer = await run_script(
                    page,
                    SINGLE_JOB_STATE_SCRIPT,
                    [job_id, JOB_NOT_FOUND_TEXT],
                    deadline.script_timeout(),
                )
            except BROWSER_ERRORS:
                answer = None

            state = read_single_job_state(answer)

            if state or deadline.is_past():
                return state

            await asyncio.sleep(FAST_POLL_INTERVAL)

    async def _start(self, page: Page, tag: str) -> bool:
        """
        Open LinkedIn and make sure the browser holds a session before any page that needs one

        :param page: Page
        :param tag: str
        :return: bool False when the browser never landed on LinkedIn
        """

        # Open main page first to verify/set the session
        debug(tag, f'Opening {HOME_URL}')
        await navigate(page, HOME_URL)
        await asyncio.sleep(self.scraper.pacer.delay)

        # The cookies are read as the document on screen would be sent them
        if not await wait_for_linkedin(page):
            warn(tag, 'The browser never landed on LinkedIn, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        has_profile = bool(self.scraper.chrome_user_data_dir)

        # A session already in the jar, which is what a persistent profile provides, wins
        # over any supplied credential. Only a profile can be carrying one, so only then is
        # it worth waiting for the navigation to deliver it.
        if has_profile:
            await AuthenticatedStrategy._wait_for_session(page)

        if not await AuthenticatedStrategy._is_authenticated_session(page):
            return await self._require_session(page, tag, has_profile)

        return True

    async def _is_newly_throttled(
        self, page: Page, tag: str, baseline: tuple[float, int] | None
    ) -> bool:
        """
        Whether the document on screen had requests refused since the baseline, slowing the
        pacer when it had
        :param page: Page
        :param tag: str
        :param baseline: tuple a reading of the same document, or None if there was none
        :return: bool
        """

        reading = await AuthenticatedStrategy._count_throttled_resources(page)

        if reading is None or baseline is None or reading[0] != baseline[0]:
            return False

        if reading[1] <= baseline[1]:
            return False

        self._slow_down(tag)
        return True

    async def _pick_location(self, page: Page, tag: str, name: str) -> PickedLocation | None:
        """
        Run the picker on the page on screen, telling a throttled list from no match

        LinkedIn refuses the typeahead request as it refuses any other, and the list it leaves
        empty reads as a name it does not know. A refusal while the picker ran makes no
        suggestion a failure; a suggestion that did arrive is kept.

        :param page: Page
        :param tag: str
        :param name: str
        :return: PickedLocation, or None when LinkedIn has no suggestion for the name
        :raises LocationPickerError: when the picker could not be operated, or its list was
            throttled
        """

        baseline = await AuthenticatedStrategy._count_throttled_resources(page)

        try:
            picked = await pick_location(page, name)
        except LocationPickerError:
            await self._is_newly_throttled(page, tag, baseline)
            raise

        if await self._is_newly_throttled(page, tag, baseline) and picked is None:
            raise LocationPickerError('The location suggestions were throttled')

        return picked

    async def resolve_location(self, page: Page, tag: str, name: str) -> PickedLocation | None:
        """
        Resolve a location name to LinkedIn's first suggestion for it; a resolved name is kept
        for the rest of the process

        The picker lives on the search page, so a search without a geoId is opened to reach it,
        which shows the location the account remembers. Nothing is submitted, so that location
        is left as it was. A picker that fails gets the page reloaded once; no match does not.

        :param page: Page
        :param tag: str
        :param name: str
        :return: PickedLocation, or None when LinkedIn has no suggestion for the name
        :raises LocationResolutionError: when the picker could not be operated or its page never
            rendered
        :raises InvalidCookieException: when LinkedIn refused every session available
        :raises BrowserClosedError: when the browser closed
        """

        picked = LOCATION_CACHE.get(name)
        if picked is not None:
            return picked

        if not await self._start(page, tag):
            raise LocationResolutionError('The browser never landed on LinkedIn')

        has_profile = bool(self.scraper.chrome_user_data_dir)
        url = f'{JOBS_SEARCH_RESULTS_URL}?' + urlencode({'keywords': 'jobs'})

        if not await self._open_results(page, tag, url, has_profile):
            raise LocationResolutionError(
                'The search page holding the location picker never rendered'
            )

        await self._check_language(page, tag)

        try:
            picked = await self._pick_location(page, tag, name)
        except (LocationPickerError, PageAnswerError, *BROWSER_ERRORS) as e:
            AuthenticatedStrategy._require_open(page)
            warn(tag, f'The location picker failed for {name!r}, reloading the page', e)
            await asyncio.sleep(self.scraper.pacer.delay)

            if not await self._open_results(page, tag, url, has_profile):
                raise LocationResolutionError(
                    'The search page holding the location picker never rendered again'
                ) from e

            await self._check_language(page, tag)

            try:
                picked = await self._pick_location(page, tag, name)
            except (LocationPickerError, PageAnswerError, *BROWSER_ERRORS) as again:
                AuthenticatedStrategy._require_open(page)
                debug(tag, await AuthenticatedStrategy._describe_page(page))
                raise LocationResolutionError(
                    f'Could not operate the location picker for {name!r}: {again}'
                ) from again

        if picked is None:
            # A picker whose page closed under it found no answer
            AuthenticatedStrategy._require_open(page)
            return None

        LOCATION_CACHE.put(name, picked)
        info(tag, f'Location {name!r} resolved to {picked.label!r} (geoId {picked.geo_id})')

        return picked

    async def scrape_job(self, page: Page, job_id: str, apply_link: bool = False) -> None:
        """
        Scrape a single job by its id

        The job's own /jobs/view/<id>/ page renders the same detail components as the search
        panel, so that page is opened and its "About the job" section waited for.

        :param page: Page
        :param job_id: str
        :param apply_link: bool
        :return: None
        """

        tag = f'[job:{job_id}]'

        if not await self._start(page, tag):
            return

        url = f'{JOBS_URL}/view/{job_id}/'

        # The page settles on either the job's detail components or its own "job not found"
        # message; anything else (a throttle that outlasted the backoff, a page that never
        # rendered) says nothing about whether the job exists. The last state read is the one
        # the page settled on.
        states: list[SingleJobState | None] = []

        async def has_job(p: Page) -> bool:
            states.append(
                await AuthenticatedStrategy._wait_for_single_job(
                    p, job_id, SINGLE_JOB_PANEL_TIMEOUT
                )
            )
            return states[-1] is not None

        if not await self._open_and_wait(page, tag, url, has_job):
            if await AuthenticatedStrategy._is_throttled(page):
                # A 429 is transient: the job may well exist, we just could not confirm it
                warn(tag, f'LinkedIn kept throttling, could not confirm job {job_id}, skip')
                return

            warn(tag, f'The page did not load, nothing can be said about job {job_id}, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return

        await self._check_language(page, tag)

        if states[-1] == 'not-found':
            warn(tag, f'Job {job_id} not found or no longer available')
            await self.emit(Events.NOT_FOUND, EventNotFound(job_id=job_id))
            return

        raw = await AuthenticatedStrategy._read_job_details(page, job_id, SINGLE_JOB_PANEL_TIMEOUT)

        if raw is None:
            warn(tag, f'The details of job {job_id} did not render, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return

        if not raw['people_settled']:
            warn(tag, f'The people of job {job_id} did not load, its hiring team is unknown')

        details = parse_job_details(raw, datetime.now())
        data = details.event_data()._replace(
            apply_link=await AuthenticatedStrategy._resolve_apply_link(tag, page, details)
            if apply_link
            else ''
        )

        info(tag, 'Processed')

        await self.emit(Events.DATA, data)

    async def _open_at_location(
        self,
        page: Page,
        tag: str,
        url: str,
        has_profile: bool,
        expected_location: str,
    ) -> str | None:
        """
        Open a page of results, once more when LinkedIn applies another location than expected
        :param page: Page
        :param tag: str
        :param url: str
        :param has_profile: bool
        :param expected_location: str the location LinkedIn should apply, '' when not known
        :return: str | None the location LinkedIn applied, None when the search is to be skipped
        """

        if not await self._open_results(page, tag, url, has_profile):
            return None

        await self._check_language(page, tag)

        # LinkedIn can apply another location than the geoId asked for
        # The control is waited for only where a location is checked; otherwise it is reported
        # as it stands
        resolved_location = await read_applied_location(
            page, APPLIED_LOCATION_TIMEOUT if expected_location else 0
        )
        if expected_location and not location_matches(expected_location, resolved_location):
            warn(
                tag,
                f'LinkedIn applied location {resolved_location!r} instead of {expected_location!r}, '
                're-opening the page',
            )
            if not await self._open_results(page, tag, url, has_profile):
                return None
            await self._check_language(page, tag)
            resolved_location = await read_applied_location(page)
            if not location_matches(expected_location, resolved_location):
                warn(
                    tag,
                    f'LinkedIn applied location {resolved_location!r} again instead of '
                    f'{expected_location!r}, skip',
                )
                return None

        return resolved_location

    @staticmethod
    async def _close_stray_tabs(page: Page, tag: str) -> None:
        """
        Close the tabs left open beside the results, which the apply button opens
        :param page: Page the results page, kept
        :param tag: str
        :return: None
        """

        for tab in page.context.pages:
            if tab is page:
                continue

            debug(tag, f'Closing tab {tab.url}')

            try:
                await tab.close()
            except BROWSER_ERRORS as e:
                # Cleaning up leftover tabs is best effort, it must never abort the query
                warn(tag, 'Failed to close a tab', e)

    async def _scrape_listed_job(
        self,
        page: Page,
        tag: str,
        query: Query,
        location: str,
        resolved_location: str,
        job_id: str,
        job_index: int,
        metrics: EventMetrics,
        processed_ids: set[str],
    ) -> JobOutcome:
        """
        Scrape one job of the results list and report how it ended
        :param page: Page
        :param tag: str
        :param query: Query
        :param location: str
        :param resolved_location: str the location LinkedIn applied to the search
        :param job_id: str
        :param job_index: int position of the job on its page
        :param metrics: EventMetrics counts of this location, updated in place
        :param processed_ids: set[str] ids delivered or skipped for this location, updated in
            place
        :return: JobOutcome 'session-lost' when the job failed on a session LinkedIn has cleared
        """

        try:
            # Wait for the card of this job to be rendered before reading it
            load_card_result = await AuthenticatedStrategy._load_job_card(page, job_id)

            if not load_card_result['success']:
                # An id that left the list belongs to a render LinkedIn has since
                # thrown away, so there is no job here to have failed
                if load_card_result['missing']:
                    debug(tag, load_card_result['error'])
                    return 'ignored'

                error(tag, load_card_result['error'], exc_info=False)
                info(tag, 'Failed to process')
                metrics.failed += 1
                return await AuthenticatedStrategy._failed_outcome(page)

            card = await run_script(
                page, READ_JOB_CARD_SCRIPT, [get_job_card_selector(job_id), job_id]
            )

            if not card:
                debug(tag, f'Job {job_id} is no longer in the results list')
                return 'ignored'

            job = parse_job_record(read_job_record(card))

            # Promoted jobs
            if query.options.skip_promoted_jobs and job.promoted:
                info(tag, 'Skipped because promoted')
                metrics.skipped += 1
                processed_ids.add(job_id)
                return 'ignored'

            # Opening the card loads its detail panel, which is what LinkedIn fetches
            # per job, and so what a throttle shows up on
            await run_script(
                page,
                '(selector) => { const card = document.querySelector(selector); if (card) { card.click(); } }',
                get_job_card_selector(job_id),
            )

            await asyncio.sleep(self.scraper.pacer.delay)

            debug(tag, f'Loading details job {job_id}')
            raw_details = await AuthenticatedStrategy._read_job_details(page, job_id)

            if raw_details is None:
                error(tag, 'Timeout on loading job details', exc_info=False)
                info(tag, 'Failed to process')
                metrics.failed += 1
                return await AuthenticatedStrategy._failed_outcome(page)

            details = parse_job_details(raw_details, datetime.now())

            # The panel can say a job is promoted when its card does not
            if query.options.skip_promoted_jobs and details.promoted:
                info(tag, 'Skipped because promoted')
                metrics.skipped += 1
                processed_ids.add(job_id)
                return 'skipped'

            if not raw_details['people_settled']:
                warn(tag, f'The people of job {job_id} did not load, its hiring team is unknown')

            data = job.event_data(
                query=query.query, location=location, job_index=job_index, details=details
            )._replace(resolved_location=resolved_location)

            if query.options.apply_link:
                data = data._replace(
                    apply_link=await AuthenticatedStrategy._resolve_apply_link(tag, page, details)
                )
            else:
                data = data._replace(apply_link='')

            info(tag, 'Processed')

            metrics.processed += 1
            processed_ids.add(job_id)

            await self.emit(Events.DATA, data)

        except CallbackException:
            # The caller's own failure, not the job's
            raise
        except Exception as e:
            # A browser that exited ends the query; whatever else a job fails on is reported,
            # and the next one is scraped
            if page.is_closed():
                raise BrowserClosedError('The browser closed, the query cannot go on') from e

            # Every remaining job of this page would fail the same way, so a lost
            # session leaves the page to the pagination loop, which rebuilds it
            outcome = await AuthenticatedStrategy._failed_outcome(page)

            try:
                error(tag, e)
                await self.emit(Events.ERROR, str(e) + '\n' + traceback.format_exc())
            finally:
                info(tag, 'Failed to process')
                metrics.failed += 1

            return outcome

        return 'processed'

    @staticmethod
    async def _failed_outcome(page: Page) -> JobOutcome:
        """
        Say whether a job that failed did so on a session LinkedIn has cleared
        :param page: Page
        :return: JobOutcome
        """

        return 'session-lost' if await AuthenticatedStrategy._is_session_lost(page) else 'failed'

    @staticmethod
    async def _count_failure(page: Page, tag: str, progress: RunProgress) -> None:
        """
        Add a failed job to the streak, ending the run once the streak is long enough to mean
        that the page has changed rather than that a job was not served
        :param page: Page
        :param tag: str
        :param progress: RunProgress holding the streak, updated in place
        :return: None
        :raises PageStructureError: when MAX_CONSECUTIVE_JOB_FAILURES jobs failed in a row
        """

        if not progress.record_failure():
            return

        debug(tag, await AuthenticatedStrategy._describe_page(page))
        raise PageStructureError(
            f'{PAGE_STRUCTURE_MESSAGE}: {MAX_CONSECUTIVE_JOB_FAILURES} jobs in a row failed'
        )

    async def _reopen_with_new_session(
        self,
        page: Page,
        tag: str,
        url: str,
        has_profile: bool,
        progress: RunProgress,
        reason: str,
        results_wait: Callable[[Page], Awaitable[bool]] = _wait_for_container,
    ) -> bool:
        """
        Rebuild a refused session and open the page again, while the recovery budget lasts
        :param page: Page
        :param tag: str
        :param url: str the page to open again
        :param has_profile: bool
        :param progress: RunProgress whose recovery budget is spent
        :param reason: str the warning that says why the session is rebuilt
        :param results_wait: callable returning whether the results rendered
        :return: bool False when the budget is spent or the page does not open
        """

        if not progress.spend_recovery():
            warn(tag, f'Session refused again after {progress.recoveries} recoveries, skip')
            return False

        warn(tag, reason)

        # Every credential is tried again here, and the page is opened once more with
        # whatever session comes out of it
        if not await self._open_results(page, tag, url, has_profile, results_wait):
            return False

        # A rebuilt session starts the streak over: the jobs before it may have failed on the
        # session it replaces
        progress.reset_failures()
        return True

    async def _scrape_page_of_jobs(
        self,
        page: Page,
        query: Query,
        location: str,
        resolved_location: str,
        pagination_index: int,
        job_ids: list[str],
        metrics: EventMetrics,
        progress: RunProgress,
        throttled_resources: tuple[float, int] | None,
    ) -> PageOfJobs:
        """
        Scrape the jobs of one page of results, in order, until the run has enough or the
        session is lost
        :param page: Page
        :param query: Query
        :param location: str
        :param resolved_location: str the location LinkedIn applied to the search
        :param pagination_index: int
        :param job_ids: list[str] the ids on this page
        :param metrics: EventMetrics counts of this location, updated in place
        :param progress: RunProgress of this location, updated in place
        :param throttled_resources: tuple[float, int] | None the last throttle reading
        :return: PageOfJobs
        :raises PageStructureError: when MAX_CONSECUTIVE_JOB_FAILURES jobs failed in a row
        """

        job_tag = f'[{query.query}][{location}]'
        next_index = 0
        session_lost = False

        # A page opened since the last reading is a document of its own, so its first job is
        # compared against this one. What the document was refused before it says nothing about
        # any job.
        baseline = await AuthenticatedStrategy._count_throttled_resources(page)
        if baseline is not None:
            throttled_resources = baseline

        # Jobs loop
        while progress.wants_more(metrics.processed) and next_index < len(job_ids):
            job_index = next_index
            job_id = job_ids[job_index]
            next_index += 1

            if job_id in progress.processed_ids:
                debug(job_tag, f'Job {job_id} was already processed, skip')
                continue

            await asyncio.sleep(self.scraper.pacer.delay)
            job_tag = (
                f'[{query.query}][{location}][{pagination_index * PAGINATION_SIZE + job_index + 1}]'
            )

            AuthenticatedStrategy._require_open(page)

            await AuthenticatedStrategy._close_stray_tabs(page, job_tag)

            outcome = await self._scrape_listed_job(
                page,
                job_tag,
                query,
                location,
                resolved_location,
                job_id,
                job_index,
                metrics,
                progress.processed_ids,
            )

            # Every job that ended reports once, failed or not: a page refusing to serve its
            # details is exactly the throttle this is here to notice, and it leaves through
            # the failure paths rather than the successful one. A job the caller stopped asks
            # the page nothing more.
            observed = await self._observe_resources(page, job_tag, throttled_resources)
            throttled_resources = observed.reading

            # A skipped job had its details served, as a delivered one did
            if outcome in ('processed', 'skipped'):
                progress.reset_failures()
            elif outcome == 'session-lost':
                session_lost = True
                break
            # A job LinkedIn refused to serve was throttled, which says nothing about the page,
            # and a job nothing can be said about is not held against it either
            elif outcome == 'failed' and observed.refused is False:
                await AuthenticatedStrategy._count_failure(page, job_tag, progress)

        return PageOfJobs(next_index, session_lost, throttled_resources)

    async def run(
        self,
        page: Page,
        search_url: str,
        query: Query,
        location: str,
        page_offset: int,
        expected_location: str = '',
    ) -> None:
        """
        Run strategy
        :param page: Page
        :param search_url: str
        :param query: Query
        :param location: str
        :param page_offset: int
        :param expected_location: str the location LinkedIn should apply, '' when not known; a
            search that applies another one is re-opened once, then skipped
        :return: None
        """

        tag = f'[{query.query}][{location}]'

        metrics = EventMetrics()

        pagination_index = page_offset

        if not await self._start(page, tag):
            return

        has_profile = bool(self.scraper.chrome_user_data_dir)

        # Open search url
        current_url = override_query_params(
            search_url, {'start': pagination_index * PAGINATION_SIZE}
        )

        resolved_location = await self._open_at_location(
            page, tag, current_url, has_profile, expected_location
        )
        if resolved_location is None:
            return

        limit = query.options.limit
        assert limit is not None  # Query.merge_options gives it a value
        progress = RunProgress(limit)

        # Which document was on screen at the last reading, and how many refused requests it
        # had made by then. It is a local on purpose: this reading belongs to a document, where
        # the pacer it feeds belongs to the account and outlives every query.

        throttled_resources: tuple[float, int] | None = None

        # BEGIN carries the total result count and must fire exactly once per location, so it
        # is guarded against the re-entry that a mid-run session recovery causes.
        begin_emitted = False
        # The total the first page of results reported, None when it could not be read
        results = ResultsTotal(total=None, capped=False)

        # Pagination loop
        while progress.wants_more(metrics.processed):
            # Verify session in loop
            if await AuthenticatedStrategy._is_session_lost(page):
                if not await self._reopen_with_new_session(
                    page,
                    tag,
                    current_url,
                    has_profile,
                    progress,
                    'Session is no longer valid, rebuilding it and re-opening this page',
                ):
                    return

                continue

            info(tag, 'Session is valid')

            await AuthenticatedStrategy._accept_cookies(page, tag)
            await AuthenticatedStrategy._close_chat_panel(page, tag)
            await AuthenticatedStrategy._dismiss_global_alert(page, tag)

            # Jobs are addressed by the id in each card's component key, never by their
            # position among the cards, which shifts whenever LinkedIn re-renders the list
            job_ids = await AuthenticatedStrategy._read_job_ids(page, tag)

            if not begin_emitted:
                begin_emitted = True
                results = await self._emit_begin(page, tag, location, resolved_location)

            await AuthenticatedStrategy._require_readable_cards(
                page, tag, job_ids, pagination_index, results.total
            )

            if job_ids is None or AuthenticatedStrategy._ends_results(tag, progress, job_ids):
                break

            page_of_jobs = await self._scrape_page_of_jobs(
                page,
                query,
                location,
                resolved_location,
                pagination_index,
                job_ids,
                metrics,
                progress,
                throttled_resources,
            )
            throttled_resources = page_of_jobs.throttled_resources
            next_index = page_of_jobs.next_index
            session_lost = page_of_jobs.session_lost

            # The jobs left on this page are not missed, they are retried: the top of this
            # loop rebuilds the session and opens the same page again
            if session_lost:
                continue

            progress.seen_ids.update(job_ids)

            if not job_ids:
                info(tag, 'No jobs found, skip')
                break

            info(tag, 'No more jobs to process in this page')

            # Check if we reached the limit of jobs to process
            if progress.reached_limit(metrics.processed):
                info(tag, 'Query limit reached!')
                self._record_pace(metrics)
                info(tag, 'Metrics:', str(metrics))
                await self.emit(Events.METRICS, metrics)
                break
            metrics.missed += len(job_ids) - next_index
            self._record_pace(metrics)
            info(tag, 'Metrics:', str(metrics))
            await self.emit(Events.METRICS, metrics)

            # Try to paginate
            pagination_index += 1

            pagination_end = progress.pagination_end(pagination_index, results)
            if pagination_end is not None:
                info(tag, pagination_end)
                break

            info(tag, f'Pagination requested [{pagination_index}]')
            current_url = override_query_params(
                search_url, {'start': pagination_index * PAGINATION_SIZE}
            )
            paginate_result = await self._open_next_page(page, current_url, tag)

            if not paginate_result['success']:
                # A page that will not render is usually just a page that will not render,
                # so the session is only questioned once pagination has failed twice - and
                # even then, only if the browser got far enough for the answer to mean
                # something. A 429 leaves it on an error page with an empty cookie jar.
                if await AuthenticatedStrategy._is_session_lost(
                    page
                ) or await AuthenticatedStrategy._is_guest_page(page):
                    if not await self._reopen_with_new_session(
                        page,
                        tag,
                        current_url,
                        has_profile,
                        progress,
                        'The session was refused while paginating, rebuilding it',
                    ):
                        return

                    continue

                info(tag, "Couldn't find more jobs for the running query", paginate_result['error'])
                return
