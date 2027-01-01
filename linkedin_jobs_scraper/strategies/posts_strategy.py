# ruff: file-ignore[SLF001] posts are scraped with the session steps of the strategy held here
"""Scrape the posts of LinkedIn's Content search.

Session, pacing and recovery are those of the AuthenticatedStrategy it holds. What is its own is
the page: when a search of posts has rendered, whether it matched nothing, and what each of its
cards holds.
"""

from __future__ import annotations

import asyncio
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
    read_post_card,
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
    AuthenticatedStrategy,
    RunProgress,
)

if TYPE_CHECKING:
    from ..utils.browser import Page

# A post card, whatever key it carries
POST_CARD_SELECTOR = 'main#workspace [role="listitem"]'

# The component key of a post card is this prefix followed by the card's own key
POST_CARD_KEY_PREFIX = 'update-card-focus'

# The heading of a search that matched no post
NO_RESULTS_TEXT = 'No results found'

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
    ) -> list[object] | None:
        """
        Read the post cards once they have stopped changing

        The cards are streamed in, and the component key that carries a post's id is the last
        piece of its card, so what has to hold still is all that is read and not just which
        cards there are.

        :param page: Page
        :param timeout: float
        :param quiet_period: float how long the cards have to hold still to count as settled
        :return: list, or None when no read succeeded before the timeout
        """

        deadline = Deadline(timeout)
        cards: list[object] | None = None
        changed_at = monotonic()

        while not deadline.is_past():
            current = await PostsStrategy._read_cards(page, deadline.script_timeout())

            # A failed read says nothing about the cards, so the last reading stands
            if current is not None:
                if current != cards:
                    cards = current
                    changed_at = monotonic()
                elif cards and monotonic() - changed_at >= quiet_period:
                    break

            await asyncio.sleep(POLL_INTERVAL)

        return cards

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
        self, page: Page, tag: str, query: PostQuery, cards: list[object], metrics: EventMetrics
    ) -> None:
        """
        Emit the post of each card, in display order, up to the limit of the query
        :param page: Page
        :param tag: str
        :param query: PostQuery
        :param cards: list
        :param metrics: EventMetrics updated in place
        :return: None
        :raises PageStructureError: when MAX_CONSECUTIVE_JOB_FAILURES cards failed in a row
        """

        progress = RunProgress(query.limit)

        for index, card in enumerate(cards, 1):
            if not progress.wants_more(metrics.processed):
                info(tag, 'Query limit reached!')
                break

            card_tag = f'{tag}[{index}]'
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

    async def run(self, page: Page, search_url: str, query: PostQuery) -> None:
        """
        Run a search of posts and deliver those of its first page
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

        # An empty list of cards never means this on its own, only the page saying so does
        if await PostsStrategy._read_results_state(page) == 'no-results':
            info(tag, 'No posts found, skip')
            return

        cards = await PostsStrategy._read_settled_cards(page)

        if not cards:
            await PostsStrategy._require_keyed_cards(page, tag)
            warn(tag, 'The posts could not be read, skip')
            debug(tag, await AuthenticatedStrategy._describe_page(page))
            return

        metrics = EventMetrics()
        await self._deliver(page, tag, query, cards, metrics)

        strategy._record_pace(metrics)
        info(tag, 'Metrics:', str(metrics))
        await strategy.emit(Events.METRICS, metrics)
