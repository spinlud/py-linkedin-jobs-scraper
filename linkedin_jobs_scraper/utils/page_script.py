"""Where the browser's answers enter Python.

Playwright types what a script answers as Any, which would silence the type checker wherever it
flows. The functions here hand it over as an unchecked object, and the readers narrow it, naming
the field that does not hold what is expected of it.

Every script is a function expression taking at most one argument, and runs in Patchright's
isolated world: it sees the page's DOM and the standard Web APIs, never the page's own globals.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from time import monotonic
from typing import TYPE_CHECKING, NamedTuple

from .job_record import RawAnchor, RawJobDetails, RawJobRecord, RawPeopleGroup, RawPerson
from .post_record import RawPostButton, RawPostCard, RawPostLink, RawPostSection

if TYPE_CHECKING:
    from .browser import Page

# An evaluate issued while a navigation is pending waits for the new document to commit, so
# none is left unbounded: a polling loop gives it what is left of its own deadline, and a
# single read this long.
SCRIPT_TIMEOUT = 10

# The least an evaluate is given, so a deadline already spent still allows one read
MIN_SCRIPT_TIMEOUT = 0.5


class PageAnswerError(ValueError):
    """The browser answered with a shape its reader does not know."""


async def run_script(
    page: Page, script: str, arg: object = None, timeout: float = SCRIPT_TIMEOUT
) -> object:
    """
    Evaluate a function expression on the page, in the isolated world
    :param page: Page
    :param script: str a function expression taking at most one argument
    :param arg: object
    :param timeout: float seconds
    :return: object the answer, unchecked
    :raises asyncio.TimeoutError: when the page has not answered in time
    """

    # The typed local is what turns Playwright's Any into an object
    answer: object = await asyncio.wait_for(page.evaluate(script, arg), timeout)
    return answer


class Deadline:
    """The end of a polling loop, on a clock no evaluate can hold back"""

    __slots__ = ('_end',)

    def __init__(self, timeout: float) -> None:
        self._end = monotonic() + timeout

    def remaining(self) -> float:
        return max(0.0, self._end - monotonic())

    def is_past(self) -> bool:
        return monotonic() >= self._end

    def script_timeout(self) -> float:
        """
        How long an evaluate issued now may take
        :return: float seconds
        """
        return max(self.remaining(), MIN_SCRIPT_TIMEOUT)


def _unexpected(key: str, expected: str, value: object) -> PageAnswerError:
    return PageAnswerError(f'{key}: expected {expected}, found {type(value).__name__}')


def as_mapping(value: object, key: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise _unexpected(key, 'an object', value)
    return value


def as_list(value: object, key: str) -> list[object]:
    if not isinstance(value, list):
        raise _unexpected(key, 'a list', value)
    return value


def as_str(value: object, key: str) -> str:
    if not isinstance(value, str):
        raise _unexpected(key, 'a string', value)
    return value


def as_texts(value: object, key: str) -> list[str]:
    return [as_str(text, key) for text in as_list(value, key)]


def read_value(raw: Mapping[str, object], key: str) -> object:
    if key not in raw:
        raise PageAnswerError(f'{key}: missing')
    return raw[key]


def read_str(raw: Mapping[str, object], key: str) -> str:
    return as_str(read_value(raw, key), key)


def read_list(raw: Mapping[str, object], key: str) -> list[object]:
    return as_list(read_value(raw, key), key)


def read_texts(raw: Mapping[str, object], key: str) -> list[str]:
    return as_texts(read_value(raw, key), key)


def read_bool(raw: Mapping[str, object], key: str) -> bool:
    value = read_value(raw, key)
    if not isinstance(value, bool):
        raise _unexpected(key, 'a boolean', value)
    return value


def as_int(value: object, key: str) -> int:
    # Python counts true and false among the integers
    if not isinstance(value, int) or isinstance(value, bool):
        raise _unexpected(key, 'an integer', value)
    return value


def read_job_record(answer: object) -> RawJobRecord:
    raw = as_mapping(answer, 'job card')
    return {
        'job_id': read_str(raw, 'job_id'),
        'card_texts': read_texts(raw, 'card_texts'),
        'card_labels': read_texts(raw, 'card_labels'),
        'card_img': read_str(raw, 'card_img'),
    }


def _read_anchor(answer: object) -> RawAnchor:
    raw = as_mapping(answer, 'anchors')
    return {
        'text': read_str(raw, 'text'),
        'href': read_str(raw, 'href'),
        'label': read_str(raw, 'label'),
    }


def _read_person(answer: object) -> RawPerson:
    raw = as_mapping(answer, 'members')
    return {'texts': read_texts(raw, 'texts'), 'link': read_str(raw, 'link')}


def _read_people_group(answer: object) -> RawPeopleGroup:
    raw = as_mapping(answer, 'people_groups')
    return {
        'heading': read_str(raw, 'heading'),
        'members': [_read_person(person) for person in read_list(raw, 'members')],
    }


def read_job_details(answer: object) -> RawJobDetails:
    raw = as_mapping(answer, 'job details')
    return {
        'job_id': read_str(raw, 'job_id'),
        'top_texts': read_texts(raw, 'top_texts'),
        'anchors': [_read_anchor(anchor) for anchor in read_list(raw, 'anchors')],
        'button_labels': read_texts(raw, 'button_labels'),
        'image_labels': read_texts(raw, 'image_labels'),
        'company_img': read_str(raw, 'company_img'),
        'description_text': read_str(raw, 'description_text'),
        'description_html': read_str(raw, 'description_html'),
        'about_texts': read_texts(raw, 'about_texts'),
        'company_texts': read_texts(raw, 'company_texts'),
        'company_description_text': read_str(raw, 'company_description_text'),
        'people_settled': read_bool(raw, 'people_settled'),
        'people_groups': [_read_people_group(group) for group in read_list(raw, 'people_groups')],
    }


def _read_post_link(answer: object) -> RawPostLink:
    raw = as_mapping(answer, 'post link')
    return {'href': read_str(raw, 'href'), 'label': read_str(raw, 'label')}


def _read_post_section(answer: object) -> RawPostSection:
    raw = as_mapping(answer, 'post section')
    return {
        'author_link': read_str(raw, 'author_link'),
        'author_texts': read_texts(raw, 'author_texts'),
        'header_texts': read_texts(raw, 'header_texts'),
        'text': read_str(raw, 'text'),
        'links': [_read_post_link(link) for link in read_list(raw, 'links')],
        'update_links': read_texts(raw, 'update_links'),
    }


def _read_post_button(answer: object) -> RawPostButton:
    raw = as_mapping(answer, 'post button')
    return {'label': read_str(raw, 'label'), 'text': read_str(raw, 'text')}


def read_post_card(answer: object) -> RawPostCard:
    raw = as_mapping(answer, 'post card')
    return {
        'key': read_str(raw, 'key'),
        'tokens': read_texts(raw, 'tokens'),
        'sections': [_read_post_section(section) for section in read_list(raw, 'sections')],
        'links': [_read_post_link(link) for link in read_list(raw, 'links')],
        'buttons': [_read_post_button(button) for button in read_list(raw, 'buttons')],
    }


def _read_suggestion(answer: object) -> dict[str, str]:
    raw = as_mapping(answer, 'suggestions')
    return {
        'href': as_str(raw.get('href') or '', 'href'),
        'text': as_str(raw.get('text') or '', 'text'),
    }


def read_suggestions(answer: list[object]) -> Iterator[dict[str, str]]:
    # Read one at a time, so a pick stops before the suggestions after it
    for suggestion in answer:
        yield _read_suggestion(suggestion)


class PickerState(NamedTuple):
    """What the location picker shows: the text of its textbox and its list of suggestions,
    each None while it is not on the page"""

    editor_text: str | None
    suggestions: Iterator[dict[str, str]] | None


def read_picker_state(answer: object) -> PickerState:
    raw = as_mapping(answer, 'picker state')
    editor_text = read_value(raw, 'editor_text')
    suggestions = read_value(raw, 'suggestions')
    return PickerState(
        editor_text=None if editor_text is None else as_str(editor_text, 'editor_text'),
        suggestions=None
        if suggestions is None
        else read_suggestions(as_list(suggestions, 'suggestions')),
    )


def read_throttle_reading(answer: object) -> tuple[float, int]:
    reading = as_list(answer, 'resource timings')
    if len(reading) != 2:
        raise PageAnswerError(f'resource timings: expected 2 values, found {len(reading)}')
    time_origin, refused = reading
    if not isinstance(time_origin, int | float):
        raise _unexpected('timeOrigin', 'a number', time_origin)
    return time_origin, as_int(refused, 'refused requests')
