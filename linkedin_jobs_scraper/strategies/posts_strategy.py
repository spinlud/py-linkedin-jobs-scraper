# ruff: file-ignore[SLF001] posts are scraped with the session steps of the strategy held here
"""Scrape the posts of LinkedIn's Content search.

Session, pacing and recovery are those of the AuthenticatedStrategy it holds. What is its own is
the page: when a search of posts has rendered, whether it matched nothing, what each of its
cards holds, and how scrolling brings more of them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from datetime import datetime, timezone
from time import monotonic
from typing import TYPE_CHECKING, Final, Literal

from ..events import EventBegin, EventMetrics, EventPostData, Events
from ..exceptions import PageStructureError
from ..query import PostQuery
from ..utils.browser_errors import BROWSER_ERRORS
from ..utils.logger import debug, error, info, warn
from ..utils.page_script import (
    SCRIPT_TIMEOUT,
    Deadline,
    PageAnswerError,
    as_list,
    as_mapping,
    read_post_card,
    read_str,
    run_script,
)
from ..utils.post_record import parse_post_card
from ..utils.session import is_on_linkedin
from .authenticated_strategy import (
    CONTAINER_WAIT_TIMEOUT,
    LIST_SETTLE_QUIET_PERIOD,
    LIST_SETTLE_TIMEOUT,
    MAX_CONSECUTIVE_JOB_FAILURES,
    PAGE_STRUCTURE_MESSAGE,
    POLL_INTERVAL,
    THROTTLE_BACKOFF_DELAYS,
    THROTTLED_STATUS,
    AuthenticatedStrategy,
    RunProgress,
    jittered_backoff,
)

if TYPE_CHECKING:
    from ..utils.browser import Page

# The element the results scroll in: the window itself does not scroll
WORKSPACE_SELECTOR = 'main#workspace'

# A post card, whatever key it carries
POST_CARD_SELECTOR = f'{WORKSPACE_SELECTOR} [role="listitem"]'

# The component key of a post card is this prefix followed by the card's own key
POST_CARD_KEY_PREFIX = 'update-card-focus'

# The heading of a search that matched no post
NO_RESULTS_TEXT = 'No results found'

# The posts an unlimited search (limit=0) delivers at most. LinkedIn sets no limit of its own, and
# the page keeps every card it has loaded.
MAX_POSTS_CEILING = 500

# How long a scroll has to bring new cards, and how long those have to hold still
SCROLL_TIMEOUT = 8
SCROLL_QUIET_PERIOD = 1

# Scrolls in a row that bring nothing new, with nothing refused, before the results have ended
MAX_EMPTY_SCROLLS = 3

# Scrolls in a row that bring nothing new and about which nothing can be said, before giving up
MAX_UNREADABLE_SCROLLS = 3

# The page asks for more posts when the end of its list comes near, so asking again takes going
# away from the end first. It asks for nothing at 2.5 screens from the end (measured).
RETRY_SCROLL_SCREENS = 3

# How long the page has to notice that the end of its list is far again
RETRY_SCROLL_PAUSE = 0.5

# One document serves the whole search and makes about two requests a post (measured), so it has
# to remember more of them than a page of jobs: a refusal it has no room for goes unnoticed.
RESOURCE_TIMING_BUFFER_SIZE = 10_000

ResultsState = Literal['cards', 'no-results']

# Says what the results page shows, '' while it shows nothing that tells
RESULTS_STATE_SCRIPT = r"""([cardSelector, noResultsText]) => {
    if (document.querySelector(cardSelector)) {
        return 'cards';
    }
    return Array.from(document.querySelectorAll('main#workspace h2'))
        .some(e => e.textContent.trim() === noResultsText) ? 'no-results' : '';
}"""

# Collects the raw pieces of every post card that carries a key, in display order, for
# `parse_post_card`. A section starts at an author's block: the link to the author that holds
# their name in paragraphs under a label, which neither the link around their picture nor the
# one around an attached page does. A reshared post has an author's block of its own.
#
# The body is clamped by CSS alone, so its text is whole without a click on "… more", the
# button at its end. Its lines are parted by <br>.
READ_POST_CARDS_SCRIPT = r"""([cardSelector, keyPrefix]) => {
    const BODY = '[data-testid="expandable-text-box"]';
    const AUTHOR_PATH = /^\/(?:in|company|showcase|school|groups)\//;

    const isBefore = (a, b) =>
        !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const isInBody = el => !!el.closest(BODY);
    const labelOf = el => el.getAttribute('aria-label') || '';
    // A reshared post shows its links as spans, which have no href
    const readLink = el => ({
        href: typeof el.href === 'string' ? el.href : '',
        label: labelOf(el),
    });

    const readBody = node => Array.from(node.childNodes, child => {
        if (child.nodeType === Node.TEXT_NODE) {
            return child.data;
        }
        if (child.nodeName === 'BR') {
            return '\n';
        }
        return child.nodeName === 'BUTTON' ? '' : readBody(child);
    }).join('');

    const readSection = (card, author, next) => {
        const isWithin = el =>
            (!author || (isBefore(author, el) && !author.contains(el))) &&
            (!next || isBefore(el, next));
        const collect = selector => Array.from(card.querySelectorAll(selector)).filter(isWithin);

        const [body] = collect(BODY);
        const isHeader = p =>
            !isInBody(p) && !p.querySelector(BODY) && (!body || isBefore(p, body));

        return {
            author_link: author ? author.href : '',
            author_texts: author
                ? Array.from(author.querySelectorAll('p'), p => p.textContent)
                : [],
            header_texts: collect('p').filter(isHeader).map(p => p.textContent),
            text: body ? readBody(body) : '',
            links: body
                ? Array.from(body.querySelectorAll('a[href], [role="link"]'), readLink)
                : [],
            update_links: collect('a[href*="/feed/update/"]')
                .filter(a => !isInBody(a))
                .map(a => a.href),
        };
    };

    const readCard = (card, key) => {
        const authors = Array.from(card.querySelectorAll('a[href]')).filter(a =>
            !isInBody(a) && AUTHOR_PATH.test(a.pathname) && a.querySelector('div[aria-label] p'));

        return {
            key,
            tokens: Array.from(
                card.querySelectorAll('[componentkey*="replaceableCommentTools"]'),
                e => e.getAttribute('componentkey')),
            sections: authors.length
                ? authors.map((author, i) => readSection(card, author, authors[i + 1]))
                : [readSection(card, null, null)],
            links: Array.from(card.querySelectorAll('a[href], [role="link"]'), readLink),
            buttons: Array.from(card.querySelectorAll('button'), button => ({
                label: labelOf(button),
                text: button.textContent,
            })),
        };
    };

    return Array.from(document.querySelectorAll(cardSelector))
        .map(card => [card, card.getAttribute('componentkey') || ''])
        .filter(([, key]) => key.startsWith(keyPrefix) && key.length > keyPrefix.length)
        .map(([card, key]) => readCard(card, key.slice(keyPrefix.length)));
}"""


# Scrolls the results to their end, or up by a number of screens when it is not 0, and says
# whether there was anything to scroll
SCROLL_SCRIPT = r"""([selector, screensUp]) => {
    const workspace = document.querySelector(selector);
    if (!workspace) {
        return false;
    }
    const top = screensUp
        ? workspace.scrollTop - screensUp * workspace.clientHeight
        : workspace.scrollHeight;
    workspace.scrollTo({top, behavior: 'instant'});
    return true;
}"""


def read_card_key(card: object) -> str:
    """
    Return the key that identifies a post card, '' when it has none that can be read
    :param card: object the card as the page answered it
    :return: str
    """

    try:
        return read_str(as_mapping(card, 'post card'), 'key')
    except PageAnswerError:
        return ''


class ScrollProgress:
    """How far one document of results has been scrolled: the keys of the cards it has shown, and
    the scrolls since it last showed a new one.

    The keys are those of the document and not of the search. A search opened again shows the
    posts already delivered first, and the scrolls through them are no sign of its end."""

    __slots__ = ('empty', 'keys', 'refusals', 'unreadable')

    def __init__(self, cards: list[object]) -> None:
        self.keys = {read_card_key(card) for card in cards}
        self.empty = 0
        self.refusals = 0
        self.unreadable = 0

    @property
    def is_stuck(self) -> bool:
        return bool(self.empty or self.refusals or self.unreadable)

    def record(self, cards: list[object], refused: bool | None) -> None:
        """
        Count a scroll by what it brought
        :param cards: list the cards read after it
        :param refused: bool whether LinkedIn refused a request, None when that is not known
        :return: None
        """

        keys = {read_card_key(card) for card in cards}

        if not keys <= self.keys:
            self.keys |= keys
            self.empty = self.refusals = self.unreadable = 0
        elif refused is None:
            self.unreadable += 1
        else:
            self.unreadable = 0
            if refused:
                self.refusals += 1
            else:
                self.empty += 1


class PostsStrategy:
    # As for the strategy it holds, the state of a query stays in locals
    __slots__ = ('_authenticated',)

    def __init__(self, authenticated: AuthenticatedStrategy) -> None:
        self._authenticated: Final = authenticated

    @staticmethod
    async def _read_results_state(
        page: Page, timeout: float = SCRIPT_TIMEOUT
    ) -> ResultsState | None:
        """
        Say what the results page on screen shows
        :param page: Page
        :param timeout: float seconds the page has to answer
        :return: str, or None while it shows neither a post card nor that nothing matched
        """

        try:
            state = await run_script(
                page, RESULTS_STATE_SCRIPT, [POST_CARD_SELECTOR, NO_RESULTS_TEXT], timeout
            )
        except BROWSER_ERRORS:
            # The document is being replaced
            return None

        if state == 'cards':
            return 'cards'
        return 'no-results' if state == 'no-results' else None

    @staticmethod
    async def _wait_for_results(page: Page, timeout: float = CONTAINER_WAIT_TIMEOUT) -> bool:
        """
        Wait for the results page to render: a post card, whatever its key, or the heading of a
        search that matched nothing
        :param page: Page
        :param timeout: float
        :return: bool
        """

        deadline = Deadline(timeout)

        while not deadline.is_past():
            if await PostsStrategy._read_results_state(page, deadline.script_timeout()):
                return True

            await asyncio.sleep(POLL_INTERVAL)

        return False

    @staticmethod
    async def _read_cards(page: Page, timeout: float = SCRIPT_TIMEOUT) -> list[object] | None:
        """
        Read every post card on the page, each still unchecked
        :param page: Page
        :param timeout: float seconds the page has to answer
        :return: list, or None when the page could not be read
        """

        try:
            cards = await run_script(
                page, READ_POST_CARDS_SCRIPT, [POST_CARD_SELECTOR, POST_CARD_KEY_PREFIX], timeout
            )
        except BROWSER_ERRORS:
            return None

        return as_list(cards, 'post cards')

    @staticmethod
    async def _read_settled_cards(
        page: Page,
        timeout: float = LIST_SETTLE_TIMEOUT,
        quiet_period: float = LIST_SETTLE_QUIET_PERIOD,
        known: Collection[str] = (),
        resources: tuple[float, int] | None = None,
    ) -> list[object] | None:
        """
        Read the post cards once new ones have arrived and stopped changing

        The cards are streamed in, and the component key that carries a post's id is the last
        piece of its card, so what has to hold still is all that is read and not just which
        cards there are. A card the page drops while the others arrive is returned as it was
        last read.

        :param page: Page
        :param timeout: float
        :param quiet_period: float how long the cards have to hold still to count as settled
        :param known: Collection the keys of the cards that are not new
        :param resources: tuple the last throttle reading, to stop waiting for new cards as soon
            as LinkedIn refuses a request; None waits for them regardless
        :return: list, or None when no read succeeded before the timeout
        """

        deadline = Deadline(timeout)
        cards: list[object] | None = None
        by_key: dict[str, object] = {}
        changed_at = monotonic()

        while not deadline.is_past():
            current = await PostsStrategy._read_cards(page, deadline.script_timeout())

            # A failed read says nothing about the cards, so the last reading stands
            if current is not None and current != cards:
                cards = current
                by_key.update((read_card_key(card), card) for card in current)
                changed_at = monotonic()

            has_new = any(key not in known for key in by_key)

            if has_new and current is not None and monotonic() - changed_at >= quiet_period:
                break

            if resources is not None and not has_new:
                reading = await AuthenticatedStrategy._count_throttled_resources(page)
                if reading is None:
                    # Judging what cannot be read is left to the caller
                    resources = None
                elif reading[0] == resources[0] and reading[1] > resources[1]:
                    break

            await asyncio.sleep(POLL_INTERVAL)

        if cards is None:
            return None

        on_page = {read_card_key(card) for card in cards}
        return [*(card for key, card in by_key.items() if key not in on_page), *cards]

    @staticmethod
    async def _require_keyed_cards(page: Page, tag: str) -> None:
        """
        Fail the run when the page shows post cards and none of them carries its key

        Without this, a page whose cards dropped their key reads as a search that matched
        nothing. Only a signed-in LinkedIn page that was not throttled is judged.

        :param page: Page whose cards were read, and none was found
        :param tag: str
        :return: None
        :raises PageStructureError: when the page shows cards
        """

        if await PostsStrategy._read_results_state(page) != 'cards':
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
            f'{PAGE_STRUCTURE_MESSAGE}: the results page shows posts but none carries its key'
        )

    @staticmethod
    def _parse_card(tag: str, card: object, query: PostQuery) -> EventPostData | None:
        """
        Turn what was read off a card into its post
        :param tag: str
        :param card: object the card as the page answered it
        :param query: PostQuery
        :return: EventPostData, or None when the card cannot be read as a post
        """

        try:
            post = parse_post_card(read_post_card(card), query.query, datetime.now(timezone.utc))
        except PageAnswerError as e:
            error(tag, 'The post card does not have the shape expected', e)
            return None

        if post is None:
            warn(tag, 'The post card shows neither an author nor any content')

        return post

    async def _deliver(
        self,
        page: Page,
        tag: str,
        query: PostQuery,
        cards: list[object],
        metrics: EventMetrics,
        progress: RunProgress,
    ) -> None:
        """
        Emit the post of each card, in display order, up to the limit of the search
        :param page: Page
        :param tag: str
        :param query: PostQuery
        :param cards: list
        :param metrics: EventMetrics updated in place
        :param progress: RunProgress of this search, updated in place
        :return: None
        :raises PageStructureError: when MAX_CONSECUTIVE_JOB_FAILURES cards failed in a row
        """

        for card in cards:
            if not progress.wants_more(metrics.processed):
                break

            card_tag = f'{tag}[{metrics.processed + metrics.failed + 1}]'
            post = PostsStrategy._parse_card(card_tag, card, query)

            if post is None:
                metrics.failed += 1
                if progress.record_failure():
                    debug(tag, await AuthenticatedStrategy._describe_page(page))
                    raise PageStructureError(
                        f'{PAGE_STRUCTURE_MESSAGE}: {MAX_CONSECUTIVE_JOB_FAILURES} posts in a row '
                        'failed'
                    )
                continue

            progress.reset_failures()
            await self._authenticated.emit(Events.POST_DATA, post)
            metrics.processed += 1
            info(card_tag, 'Processed')

    @staticmethod
    def _take_unseen(cards: list[object], progress: RunProgress) -> list[object]:
        """
        Return the cards the search has not met yet, and remember them

        A card is remembered whether or not its post can be read, so one that cannot is tried
        once.

        :param cards: list
        :param progress: RunProgress of this search, updated in place
        :return: list
        """

        unseen: list[object] = []

        for card in cards:
            key = read_card_key(card)
            if key not in progress.seen_ids:
                progress.seen_ids.add(key)
                unseen.append(card)

        return unseen

    async def _report(self, tag: str, metrics: EventMetrics) -> None:
        """
        Emit the metrics of the search so far
        :param tag: str
        :param metrics: EventMetrics
        :return: None
        """

        self._authenticated._record_pace(metrics)
        info(tag, 'Metrics:', str(metrics))
        await self._authenticated.emit(Events.METRICS, metrics)

    @staticmethod
    async def _widen_resource_timings(page: Page) -> None:
        """
        Let the document remember the requests of a whole search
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

    @staticmethod
    async def _is_session_refused(page: Page) -> bool:
        """
        Return True when LinkedIn cleared the session, or kept it and shows the logged out page
        :param page: Page
        :return: bool
        """

        return await AuthenticatedStrategy._is_session_lost(
            page
        ) or await AuthenticatedStrategy._is_guest_page(page)

    @staticmethod
    async def _scroll_to_end(page: Page, is_retry: bool) -> bool:
        """
        Scroll the results to their end, for the page to ask LinkedIn for more
        :param page: Page
        :param is_retry: bool whether the results are at their end already, and have to leave it
            first for the page to ask again
        :return: bool False when the results could not be scrolled
        """

        try:
            if is_retry:
                await run_script(page, SCROLL_SCRIPT, [WORKSPACE_SELECTOR, RETRY_SCROLL_SCREENS])
                await asyncio.sleep(RETRY_SCROLL_PAUSE)

            return bool(await run_script(page, SCROLL_SCRIPT, [WORKSPACE_SELECTOR, 0]))
        except BROWSER_ERRORS:
            return False

    @staticmethod
    def _has_ended(tag: str, scroll: ScrollProgress) -> bool:
        """
        Say whether scrolling on is of no use, logging why
        :param tag: str
        :param scroll: ScrollProgress
        :return: bool
        """

        if scroll.refusals > len(THROTTLE_BACKOFF_DELAYS):
            warn(
                tag,
                f'LinkedIn kept throttling this run after {len(THROTTLE_BACKOFF_DELAYS)} waits, '
                'stop. Raise slow_mo to ask for less',
            )
            return True

        if scroll.unreadable >= MAX_UNREADABLE_SCROLLS:
            warn(tag, f'The page could not be read after {scroll.unreadable} scrolls, stop')
            return True

        if scroll.empty >= MAX_EMPTY_SCROLLS:
            info(tag, f'No new post after {scroll.empty} scrolls, the results have ended')
            return True

        return False

    async def _scrape_document(
        self,
        page: Page,
        tag: str,
        query: PostQuery,
        metrics: EventMetrics,
        progress: RunProgress,
    ) -> bool:
        """
        Deliver the posts of the results on screen, scrolling for more until the search has
        enough, its results end or the session is refused
        :param page: Page
        :param tag: str
        :param query: PostQuery
        :param metrics: EventMetrics updated in place
        :param progress: RunProgress of this search, updated in place
        :return: bool True when the session was refused and the search has more to deliver
        :raises PageStructureError: when LinkedIn's page no longer has the structure it reads
        """

        strategy = self._authenticated

        await PostsStrategy._widen_resource_timings(page)
        resources = await AuthenticatedStrategy._count_throttled_resources(page)

        # An empty list of cards never means this on its own, only the page saying so does
        if await PostsStrategy._read_results_state(page) == 'no-results':
            info(tag, 'No posts found, skip')
            return False

        cards = await PostsStrategy._read_settled_cards(page)

        if not cards:
            if await PostsStrategy._is_session_refused(page):
                return True
            await PostsStrategy._require_keyed_cards(page, tag)
            warn(tag, 'The posts could not be read, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return False

        scroll = ScrollProgress(cards)
        refused: bool | None = False

        while True:
            unseen = PostsStrategy._take_unseen(cards, progress)
            await self._deliver(page, tag, query, unseen, metrics, progress)

            if unseen or refused:
                await self._report(tag, metrics)

            if progress.reached_limit(metrics.processed):
                info(
                    tag,
                    'Query limit reached!'
                    if query.limit
                    else f'Reached the ceiling of {progress.limit} posts of an unlimited search',
                )
                return False

            AuthenticatedStrategy._require_open(page)

            # Asked before whether the results have ended, which a refused session looks like
            if await PostsStrategy._is_session_refused(page):
                return True

            if PostsStrategy._has_ended(tag, scroll):
                return False

            if refused and scroll.refusals:
                waited = jittered_backoff(THROTTLE_BACKOFF_DELAYS[scroll.refusals - 1])
                warn(
                    tag,
                    f'LinkedIn is throttling this run (HTTP {THROTTLED_STATUS}), '
                    f'waiting {round(waited, 1)}s before asking again',
                )
                await asyncio.sleep(waited)

            await asyncio.sleep(strategy.scraper.pacer.delay)

            scrolled = await PostsStrategy._scroll_to_end(page, scroll.is_stuck)
            read = await PostsStrategy._read_settled_cards(
                page, SCROLL_TIMEOUT, SCROLL_QUIET_PERIOD, scroll.keys, resources
            )
            cards = read or []
            observed = await strategy._observe_resources(page, tag, resources)
            resources = observed.reading
            refused = observed.refused if scrolled else None
            if read is None and not refused:
                # Cards that could not be read are not known to hold nothing new
                refused = None
            scroll.record(cards, refused)

    async def run(self, page: Page, search_url: str, query: PostQuery) -> None:
        """
        Run a search of posts, delivering them as scrolling brings them
        :param page: Page
        :param search_url: str
        :param query: PostQuery
        :return: None
        :raises PageStructureError: when LinkedIn's page no longer has the structure it reads
        """

        tag = f'[{query.query}]'
        strategy = self._authenticated

        if not await strategy._start(page, tag):
            return

        has_profile = bool(strategy.scraper.chrome_user_data_dir)

        if not await strategy._open_results(
            page, tag, search_url, has_profile, PostsStrategy._wait_for_results
        ):
            return

        await strategy._check_language(page, tag)

        # LinkedIn reports no total for a search of posts, and applies no location to it
        await strategy.emit(Events.BEGIN, EventBegin())

        metrics = EventMetrics()
        progress = RunProgress(query.limit or MAX_POSTS_CEILING)

        while await self._scrape_document(page, tag, query, metrics, progress):
            if not await strategy._reopen_with_new_session(
                page,
                tag,
                search_url,
                has_profile,
                progress,
                'The session was refused, rebuilding it and searching again',
                PostsStrategy._wait_for_results,
            ):
                return
