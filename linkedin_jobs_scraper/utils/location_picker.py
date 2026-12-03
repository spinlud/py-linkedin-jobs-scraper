"""Turn a location name into a LinkedIn geoId through the search page's own location picker.

LinkedIn drops a free-text `location=` parameter, and its typeahead endpoint is a React
Server Components action with an opaque body that a plain replay answers with HTTP 500. So
a name is resolved the way a person does it: open the "Location <current>" control, type
the name, and read the `geoId` of the first suggestion from its href. No suggestion is
clicked, so the resolution itself does not search anything.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from .browser import Page
from .browser_errors import BROWSER_ERRORS
from .page_script import (
    SCRIPT_TIMEOUT,
    Deadline,
    PageAnswerError,
    PickerState,
    as_str,
    read_picker_state,
    run_script,
)
from .url import get_query_params


class LocationSelectors:
    # The control's aria-label is "Location " followed by the location on screen
    control = '[aria-label^="Location "]'
    text_editor = '[componentkey="LocationTypeahead_TextEditor"]'
    suggestions = '[componentkey="semanticSearchBoxLocationList"]'


# Typed suggestions carry this `origin` in their href. The list also holds the account's
# recent locations and LinkedIn's own picks before anything is typed (`..._HISTORY`,
# `..._SUGGESTION`), which must never be taken for a match.
AUTOCOMPLETE_ORIGIN = 'JOB_SEARCH_PAGE_LOCATION_AUTOCOMPLETE'

# How long to wait for the control to appear, and for the picker to open once it has. The
# opening gets two clicks, since one can be lost while the page hydrates or re-renders: the
# second one only once the first has had its share of the time.
CONTROL_TIMEOUT = 15
OPEN_ATTEMPT_TIMEOUTS = (5, 10)
# How long the textbox gets to show the typed name, and how often it is typed. The textbox is
# a ProseMirror editor, which a keystroke can fail to clear.
READ_BACK_TIMEOUT = 1
TYPE_ATTEMPTS = 2
# How long suggestions get to follow the typed name. A name with no match leaves the list
# empty, which only the timeout can tell apart from a list still on its way.
SUGGESTIONS_TIMEOUT = 6
# The location control paints apart from the cards a results page is waited for by
APPLIED_LOCATION_TIMEOUT = 5
POLL_INTERVAL = 0.2

IS_PRESENT_SCRIPT = '(selector) => !!document.querySelector(selector)'

# The textbox and the suggestions are read together, so a list is only ever trusted for the
# text it was shown beside. Each is null while it is not on the page.
READ_PICKER_STATE_SCRIPT = r"""([editorSelector, listSelector]) => {
    const editor = document.querySelector(editorSelector);
    const list = document.querySelector(listSelector);
    return {
        editor_text: editor ? editor.innerText : null,
        suggestions: list
            ? Array.from(list.querySelectorAll('a[href]'))
                .map(a => ({ href: a.getAttribute('href'), text: (a.innerText || '').trim() }))
            : null,
    };
}"""


class PickedLocation(NamedTuple):
    geo_id: str
    label: str


CONTROL_LABEL_PREFIX = 'Location '

# LinkedIn's new search page offers no worldwide search: every way of asking for one leaves
# the account's remembered location applied, and the picker suggests nothing for the name.
WORLDWIDE = 'Worldwide'

READ_CONTROL_LABEL_SCRIPT = r"""(selector) => {
    const control = document.querySelector(selector);
    return control ? control.getAttribute('aria-label') : null;
}"""


def is_worldwide(name: str) -> bool:
    return name.strip().lower() == WORLDWIDE.lower()


def applied_location_name(label: str | None) -> str:
    """
    The location named by the control's aria-label ("Location <name>"), '' when it names none
    :param label: str | None
    :return: str
    """
    text = (label or '').strip() + ' '
    if not text.startswith(CONTROL_LABEL_PREFIX):
        return ''
    return text[len(CONTROL_LABEL_PREFIX) :].strip()


def _first_segment(name: str) -> str:
    return name.split(',', maxsplit=1)[0].strip().lower()


def location_matches(expected: str, applied: str) -> bool:
    """
    Whether the applied location is the expected one, compared on the first comma-separated
    segment: the picker says "Rome, Latium, Italy" where the control may say "Rome"
    :param expected: str
    :param applied: str
    :return: bool
    """
    return _first_segment(expected) != '' and _first_segment(expected) == _first_segment(applied)


async def read_applied_location(page: Page, timeout: float = APPLIED_LOCATION_TIMEOUT) -> str:
    """
    The location the search page on screen applied, read from the location control once it
    names one
    :param page: Page
    :param timeout: float seconds to wait for the control
    :return: str, '' when the control named no location in time
    """
    deadline = Deadline(timeout)
    while True:
        try:
            label = as_str(
                await run_script(
                    page,
                    READ_CONTROL_LABEL_SCRIPT,
                    LocationSelectors.control,
                    deadline.script_timeout(),
                )
                or '',
                'aria-label',
            )
        except (PageAnswerError, *BROWSER_ERRORS):
            # The document is being replaced, or the control is not the one expected
            label = ''
        name = applied_location_name(label)
        if name or deadline.is_past():
            return name
        await asyncio.sleep(POLL_INTERVAL)


class LocationPickerError(Exception):
    """Raised when the location picker could not be operated, as opposed to finding no match"""


def first_suggestion(suggestions: Iterable[Mapping[str, str | None]]) -> PickedLocation | None:
    """
    The first typed suggestion that carries a geoId
    :param suggestions: iterable of {'href': str, 'text': str} in display order
    :return: PickedLocation | None
    """
    for suggestion in suggestions:
        params = get_query_params(suggestion.get('href') or '')
        geo_id = params.get('geoId', '')
        if params.get('origin') == AUTOCOMPLETE_ORIGIN and geo_id.isdigit():
            return PickedLocation(geo_id=geo_id, label=suggestion.get('text') or '')
    return None


def normalize(text: str) -> str:
    """
    The text with its whitespace collapsed, as the textbox shows a typed name
    :param text: str
    :return: str
    """
    return ' '.join(text.split())


async def _is_present(page: Page, css: str, timeout: float = SCRIPT_TIMEOUT) -> bool:
    try:
        return bool(await run_script(page, IS_PRESENT_SCRIPT, css, timeout))
    except BROWSER_ERRORS:
        # The document is being replaced
        return False


async def _wait_for(page: Page, css: str, deadline: Deadline) -> bool:
    while not page.is_closed():
        if await _is_present(page, css, deadline.script_timeout()):
            return True
        if deadline.is_past():
            return False
        await asyncio.sleep(POLL_INTERVAL)
    return False


async def _open_picker(page: Page) -> None:
    """
    Open the location picker, unless its textbox is already on the page
    :param page: Page
    :return: None
    :raises LocationPickerError: when the textbox never appeared
    """

    if await _is_present(page, LocationSelectors.text_editor):
        return

    if not await _wait_for(page, LocationSelectors.control, Deadline(CONTROL_TIMEOUT)):
        raise LocationPickerError('The location control never appeared')

    last = len(OPEN_ATTEMPT_TIMEOUTS) - 1
    for attempt, timeout in enumerate(OPEN_ATTEMPT_TIMEOUTS):
        # A click on the control of an open picker closes it
        if await _is_present(page, LocationSelectors.text_editor):
            return
        # The click and the wait for the textbox share the attempt's time
        deadline = Deadline(timeout)
        try:
            # A scripted click does not open the picker; a pointer click does
            await page.locator(LocationSelectors.control).first.click(
                timeout=deadline.script_timeout() * 1000
            )
        except BROWSER_ERRORS:
            if attempt == last or page.is_closed():
                raise
            continue
        if await _wait_for(page, LocationSelectors.text_editor, deadline):
            return

    raise LocationPickerError('The location textbox never appeared')


async def _read_picker_state(page: Page, timeout: float) -> PickerState:
    return read_picker_state(
        await run_script(
            page,
            READ_PICKER_STATE_SCRIPT,
            [LocationSelectors.text_editor, LocationSelectors.suggestions],
            timeout,
        )
    )


async def _read_back(page: Page, name: str) -> str | None:
    """
    Wait for the textbox to show the name
    :param page: Page
    :param name: str normalized
    :return: str | None what the textbox shows instead of the name, None once it shows it
    """

    deadline = Deadline(READ_BACK_TIMEOUT)
    while True:
        editor_text = (await _read_picker_state(page, deadline.script_timeout())).editor_text
        shown = normalize(editor_text or '')
        if editor_text is not None and shown == name:
            return None
        if deadline.is_past():
            return shown
        await asyncio.sleep(POLL_INTERVAL)


async def _type_name(page: Page, name: str) -> None:
    """
    Replace the text of the textbox with the name
    :param page: Page
    :param name: str normalized
    :return: None
    :raises LocationPickerError: when the textbox does not show the name after the last attempt
    """

    shown: str | None = None
    for _ in range(TYPE_ATTEMPTS):
        await page.locator(LocationSelectors.text_editor).first.click(
            timeout=CONTROL_TIMEOUT * 1000
        )
        # A DOM selection does not clear a ProseMirror editor: Backspace then deletes the last
        # character only. The keyboard's select all does.
        await page.keyboard.press('ControlOrMeta+a')
        await page.keyboard.press('Backspace')
        await page.keyboard.type(name)
        shown = await _read_back(page, name)
        if shown is None:
            return

    raise LocationPickerError(f'The location textbox shows {shown!r} instead of {name!r}')


def _first_shown_suggestion(state: PickerState, name: str) -> tuple[bool, PickedLocation | None]:
    """
    Whether the list on the page answers for the name, and its first typed suggestion if so
    :param state: PickerState
    :param name: str normalized
    :return: tuple
    """

    if state.suggestions is None or state.editor_text is None:
        return False, None
    if normalize(state.editor_text) != name:
        return False, None
    return True, first_suggestion(state.suggestions)


async def pick_location(page: Page, name: str) -> PickedLocation | None:
    """
    Type a name into the location picker of the search page on screen and read its first match

    The browser must be on a jobs search-results page. The picker is left open with the name
    typed into it; nothing is submitted.

    :param page: Page
    :param name: str
    :return: PickedLocation, or None when LinkedIn suggests nothing for the name
    :raises LocationPickerError: when the name is empty, the picker could not be opened or
        typed into, or its suggestions could never be read beside the name
    """

    wanted = normalize(name)
    if not wanted:
        raise LocationPickerError('The location name is empty')

    await _open_picker(page)
    await _type_name(page, wanted)

    # Only a list still read beside the name when the time is up can say it matches nothing:
    # the list shown just after typing can be the one from before it
    is_read = False
    deadline = Deadline(SUGGESTIONS_TIMEOUT)
    while not deadline.is_past():
        await asyncio.sleep(POLL_INTERVAL)
        try:
            state = await _read_picker_state(page, deadline.script_timeout())
            is_read, picked = _first_shown_suggestion(state, wanted)
        except PageAnswerError:
            is_read = False
            continue
        except BROWSER_ERRORS:
            if page.is_closed():
                raise
            is_read = False
            continue
        if picked is not None:
            return picked

    if not is_read:
        raise LocationPickerError('The location suggestions could not be read')

    return None


class LocationCache:
    """
    Names already resolved in this process

    Only a match is kept: no suggestion can mean a slow or throttled list as well as an unknown
    name, so a name without one is asked again.
    """

    def __init__(self) -> None:
        self._entries: dict[str, PickedLocation] = {}

    @staticmethod
    def _key(name: str) -> str:
        return normalize(name).lower()

    def get(self, name: str) -> PickedLocation | None:
        return self._entries.get(self._key(name))

    def put(self, name: str, picked: PickedLocation) -> None:
        self._entries[self._key(name)] = picked


LOCATION_CACHE = LocationCache()
