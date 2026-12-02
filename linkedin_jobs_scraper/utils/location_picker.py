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
from .page_script import Deadline, as_str, read_suggestions, run_script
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

# How long to wait for the picker to open, and for suggestions to follow the typed name.
# A name with no match leaves the list empty, which only the timeout can tell apart from a
# list still on its way.
CONTROL_TIMEOUT = 15
SUGGESTIONS_TIMEOUT = 6
# The location control paints apart from the cards a results page is waited for by
APPLIED_LOCATION_TIMEOUT = 5
POLL_INTERVAL = 0.2

READ_SUGGESTIONS_SCRIPT = r"""(selector) => {
    const list = document.querySelector(selector);
    if (!list) {
        return null;
    }
    return Array.from(list.querySelectorAll('a[href]'))
        .map(a => ({ href: a.getAttribute('href'), text: (a.innerText || '').trim() }));
}"""

# Selects the whole content of the contenteditable textbox, so the next keystroke replaces it
# whatever platform modifier "select all" would need
SELECT_EDITOR_CONTENT_SCRIPT = r"""(selector) => {
    const editor = document.querySelector(selector);
    if (!editor) {
        return false;
    }
    editor.focus();
    const range = document.createRange();
    range.selectNodeContents(editor);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    return true;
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
            label = await run_script(
                page,
                READ_CONTROL_LABEL_SCRIPT,
                LocationSelectors.control,
                deadline.script_timeout(),
            )
        except BROWSER_ERRORS:
            # The document is being replaced
            label = None
        name = applied_location_name(as_str(label or '', 'aria-label'))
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


async def _wait_for(page: Page, css: str, timeout: float) -> bool:
    deadline = Deadline(timeout)
    while not deadline.is_past():
        try:
            if await run_script(
                page,
                '(selector) => !!document.querySelector(selector)',
                css,
                deadline.script_timeout(),
            ):
                return True
        except BROWSER_ERRORS:
            # The document is being replaced
            pass
        await asyncio.sleep(POLL_INTERVAL)
    return False


async def pick_location(page: Page, name: str) -> PickedLocation | None:
    """
    Type a name into the location picker of the search page on screen and read its first match

    The browser must be on a jobs search-results page. The picker is left open with the name
    typed into it; nothing is submitted.

    :param page: Page
    :param name: str
    :return: PickedLocation, or None when LinkedIn suggests nothing for the name
    :raises LocationPickerError: when the picker could not be opened or typed into, or its
        suggestions could never be read
    """

    if not await _wait_for(page, LocationSelectors.control, CONTROL_TIMEOUT):
        raise LocationPickerError('The location control never appeared')

    # A scripted click does not open the picker; a pointer click does
    await page.locator(LocationSelectors.control).first.click(timeout=CONTROL_TIMEOUT * 1000)

    if not await _wait_for(page, LocationSelectors.text_editor, CONTROL_TIMEOUT):
        raise LocationPickerError('The location textbox never appeared')

    await page.locator(LocationSelectors.text_editor).first.click(timeout=CONTROL_TIMEOUT * 1000)

    if not await run_script(page, SELECT_EDITOR_CONTENT_SCRIPT, LocationSelectors.text_editor):
        raise LocationPickerError('The location textbox could not be selected')

    await page.keyboard.press('Backspace')
    await page.keyboard.type(name)

    # Only a list that was read can say the name matches nothing
    is_read = False
    deadline = Deadline(SUGGESTIONS_TIMEOUT)
    while not deadline.is_past():
        await asyncio.sleep(POLL_INTERVAL)
        try:
            suggestions = await run_script(
                page,
                READ_SUGGESTIONS_SCRIPT,
                LocationSelectors.suggestions,
                deadline.script_timeout(),
            )
        except BROWSER_ERRORS:
            continue
        is_read = True
        picked = first_suggestion(read_suggestions(suggestions))
        if picked is not None:
            return picked

    if not is_read:
        raise LocationPickerError('The location suggestions could not be read')

    return None


class LocationCache:
    """
    Names already resolved in this process, matches and misses alike

    A picker that could not be operated is not cached: that says nothing about the name.
    """

    def __init__(self) -> None:
        self._entries: dict[str, PickedLocation | None] = {}

    @staticmethod
    def _key(name: str) -> str:
        return ' '.join(name.split()).lower()

    def get(self, name: str) -> tuple[bool, PickedLocation | None]:
        key = self._key(name)
        return key in self._entries, self._entries.get(key)

    def put(self, name: str, picked: PickedLocation | None) -> None:
        self._entries[self._key(name)] = picked


LOCATION_CACHE = LocationCache()
