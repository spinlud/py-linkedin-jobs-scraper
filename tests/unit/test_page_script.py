"""What the browser answers enters Python through readers, which name the field that is wrong."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

import pytest

import linkedin_jobs_scraper
from linkedin_jobs_scraper.query import Query, QueryOptions
from linkedin_jobs_scraper.strategies import authenticated_strategy
from linkedin_jobs_scraper.strategies.authenticated_strategy import (
    AuthenticatedStrategy,
    read_single_job_state,
)
from linkedin_jobs_scraper.utils import location_picker
from linkedin_jobs_scraper.utils.location_picker import PickedLocation, first_suggestion
from linkedin_jobs_scraper.utils.page_script import (
    MIN_SCRIPT_TIMEOUT,
    PageAnswerError,
    as_int,
    as_mapping,
    as_str,
    read_job_details,
    read_job_record,
    read_list,
    read_picker_state,
    read_post_card,
    read_str,
    read_suggestions,
    read_texts,
    read_throttle_reading,
    read_value,
    run_script,
)
from tests.unit.test_job_events import FakePage, _scraper


class EchoPage(FakePage):
    """Answers each evaluate with the script and the argument it received."""

    def answer(self, script: str, arg: object) -> object:
        return [script, arg]


def test_a_script_and_its_argument_reach_the_page_unchanged() -> None:
    page = EchoPage()

    answer = asyncio.run(run_script(page, '(x) => x', ['a', 1]))  # type: ignore[arg-type]  # a fake page

    assert answer == ['(x) => x', ['a', 1]]
    assert page.worlds == [None]


def test_no_page_script_runs_outside_the_isolated_world(monkeypatch: pytest.MonkeyPatch) -> None:
    page = FakePage()
    scraper = _scraper(monkeypatch, page)

    scraper.run(Query(query='engineer', options=QueryOptions(locations=['103350119'], limit=2)))

    assert page.worlds
    assert all(world is None for world in page.worlds)


def test_no_module_chooses_the_world_a_script_runs_in() -> None:
    package = Path(linkedin_jobs_scraper.__file__).parent
    sources = sorted(package.rglob('*.py'))

    assert sources
    assert [str(f) for f in sources if 'isolated_context' in f.read_text(encoding='utf-8')] == []


class BlockedPage(FakePage):
    """A page whose every evaluate waits forever, as one does behind a pending navigation."""

    async def evaluate(
        self, script: str, arg: object = None, isolated_context: bool | None = None
    ) -> object:
        await asyncio.Event().wait()
        return None


def test_a_polling_deadline_holds_while_an_evaluate_blocks() -> None:
    timeout = 0.3
    start = time.monotonic()

    rendered = asyncio.run(
        AuthenticatedStrategy._wait_for_container(BlockedPage(), timeout=timeout)  # type: ignore[arg-type]  # a fake page
    )

    assert rendered is False
    assert time.monotonic() - start < timeout + MIN_SCRIPT_TIMEOUT + 0.5


def test_a_script_the_page_never_answers_times_out() -> None:
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(run_script(BlockedPage(), '() => 1', timeout=0.1))  # type: ignore[arg-type]  # a fake page


SCRIPTS = sorted(
    (f'{module.__name__}.{name}', value)
    for module in (authenticated_strategy, location_picker)
    for name, value in vars(module).items()
    if name.endswith('_SCRIPT') and isinstance(value, str)
)


def test_the_module_scripts_are_found() -> None:
    names = {name.rsplit('.', 1)[1] for name, _ in SCRIPTS}
    assert {'GET_JOB_IDS_SCRIPT', 'READ_PICKER_STATE_SCRIPT'} <= names


@pytest.mark.parametrize('name, script', SCRIPTS)
def test_a_module_script_is_a_function_expression(name: str, script: str) -> None:
    assert script.strip().startswith('('), name
    assert '=>' in script, name
    assert 'arguments[' not in script, name


def test_readers_return_what_the_page_holds() -> None:
    raw = {'title': 'Engineer', 'texts': ['a', ''], 'mixed': [1, None], 'nothing': None}

    assert as_mapping(raw, 'card') == raw
    assert as_str('Engineer', 'title') == 'Engineer'
    assert read_value(raw, 'nothing') is None
    assert read_str(raw, 'title') == 'Engineer'
    assert read_list(raw, 'mixed') == [1, None]
    assert read_texts(raw, 'texts') == ['a', '']


@pytest.mark.parametrize(
    'read, message',
    [
        (lambda: as_mapping(['a'], 'card'), 'card: expected an object, found list'),
        (lambda: as_str(None, 'title'), 'title: expected a string, found NoneType'),
        (lambda: read_value({}, 'title'), 'title: missing'),
        (lambda: read_str({'title': 1}, 'title'), 'title: expected a string, found int'),
        (lambda: read_list({'texts': 'ab'}, 'texts'), 'texts: expected a list, found str'),
        (lambda: read_texts({'texts': ['a', None]}, 'texts'), 'texts: expected a string'),
    ],
)
def test_a_reader_names_the_field_and_the_type_it_held(
    read: Callable[[], object], message: str
) -> None:
    with pytest.raises(PageAnswerError, match=message):
        read()


def test_a_wrong_answer_is_a_value_error() -> None:
    assert issubclass(PageAnswerError, ValueError)


CARD = {
    'job_id': '4438239210',
    'card_texts': ['Junior Software Engineer', 'Lexroom', 'Milan (Hybrid)'],
    'card_labels': ['Dismiss Junior Software Engineer job'],
    'card_img': 'https://media.licdn.com/logo',
}
ANCHOR = {
    'text': 'Lexroom',
    'href': 'https://www.linkedin.com/company/lexroom/life',
    'label': '',
}
PERSON = {
    'texts': ['Ada Example', '• 3rd+', 'Founding AI Engineer', ''],
    'link': 'https://www.linkedin.com/in/ada-example/',
}
PEOPLE_GROUP = {'heading': 'Meet the hiring team', 'members': [PERSON]}
DETAILS = {
    'job_id': '4438239210',
    'top_texts': ['Lexroom', 'Junior Software Engineer'],
    'anchors': [ANCHOR],
    'button_labels': ['Easy Apply to this job'],
    'image_labels': ['Verified job'],
    'company_img': '',
    'description_text': 'About the job',
    'description_html': '<h2>About the job</h2>',
    'about_texts': ['About the job'],
    'company_texts': [],
    'company_description_text': '',
    'people_settled': True,
    'people_groups': [PEOPLE_GROUP],
}


def test_a_job_card_is_read_as_the_page_gave_it() -> None:
    assert read_job_record(CARD) == CARD


@pytest.mark.parametrize('field', CARD)
def test_a_job_card_names_its_wrong_field(field: str) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_job_record({**CARD, field: None})


def test_job_details_are_read_as_the_page_gave_them() -> None:
    assert read_job_details(DETAILS) == DETAILS


@pytest.mark.parametrize('field', DETAILS)
def test_job_details_name_their_wrong_field(field: str) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_job_details({**DETAILS, field: None})


@pytest.mark.parametrize('field', DETAILS)
def test_job_details_name_their_missing_field(field: str) -> None:
    answer = {key: value for key, value in DETAILS.items() if key != field}
    with pytest.raises(PageAnswerError, match=f'^{field}: missing'):
        read_job_details(answer)


@pytest.mark.parametrize('field', ANCHOR)
def test_job_details_name_the_wrong_field_of_an_anchor(field: str) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_job_details({**DETAILS, 'anchors': [ANCHOR, {**ANCHOR, field: None}]})


@pytest.mark.parametrize('field', PEOPLE_GROUP)
def test_job_details_name_the_wrong_field_of_a_group_of_people(field: str) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_job_details(
            {**DETAILS, 'people_groups': [PEOPLE_GROUP, {**PEOPLE_GROUP, field: None}]}
        )


@pytest.mark.parametrize('field', PERSON)
def test_job_details_name_the_wrong_field_of_a_person(field: str) -> None:
    group = {**PEOPLE_GROUP, 'members': [PERSON, {**PERSON, field: None}]}
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_job_details({**DETAILS, 'people_groups': [group]})


@pytest.mark.parametrize('field', [*PEOPLE_GROUP, *PERSON])
def test_job_details_name_the_missing_field_of_people(field: str) -> None:
    person = {key: value for key, value in PERSON.items() if key != field}
    group = {**PEOPLE_GROUP, 'members': [person]}
    group = {key: value for key, value in group.items() if key != field}
    with pytest.raises(PageAnswerError, match=f'^{field}: missing'):
        read_job_details({**DETAILS, 'people_groups': [group]})


@pytest.mark.parametrize('settled', [0, 1, 'true'])
def test_whether_people_settled_is_a_boolean(settled: object) -> None:
    with pytest.raises(PageAnswerError, match=r'^people_settled: expected a boolean'):
        read_job_details({**DETAILS, 'people_settled': settled})


def test_an_svg_anchor_names_its_link() -> None:
    # What Chrome returns for `a.href` on an anchor drawn in an SVG
    svg_anchor = {**ANCHOR, 'href': {'animVal': '/y', 'baseVal': '/y'}}

    with pytest.raises(PageAnswerError, match=r'^href: expected a string, found dict'):
        read_job_details({**DETAILS, 'anchors': [svg_anchor]})


POST_LINK = {'href': 'https://www.linkedin.com/company/acme/', 'label': 'View company: Acme'}
POST_SECTION = {
    'author_link': 'https://www.linkedin.com/in/ada-example/',
    'author_texts': ['Ada Example', '• 3rd+'],
    'header_texts': ['Head of Engineering', '3d • '],
    'text': 'We are hiring',
    'links': [POST_LINK],
    'update_links': [],
}
POST_BUTTON = {'label': 'Comment', 'text': '\u200b'}
POST_CARD = {
    'key': 'kA1b2C3',
    'tokens': ['CgsI-replaceableCommentToolskA1b2C3'],
    'sections': [POST_SECTION],
    'links': [POST_LINK],
    'buttons': [POST_BUTTON],
}


def test_a_post_card_is_read_as_the_page_gave_it() -> None:
    assert read_post_card(POST_CARD) == POST_CARD


@pytest.mark.parametrize('answer', [None, [], 'card'])
def test_a_post_card_that_is_no_object_is_refused(answer: object) -> None:
    with pytest.raises(PageAnswerError, match=r'^post card: expected an object'):
        read_post_card(answer)


@pytest.mark.parametrize(
    'part, holder',
    [
        (POST_CARD, None),
        (POST_SECTION, 'sections'),
        (POST_LINK, 'links'),
        (POST_BUTTON, 'buttons'),
    ],
)
def test_a_post_card_names_its_wrong_or_missing_field(
    part: dict[str, object], holder: str | None
) -> None:
    for field in part:
        without = {key: value for key, value in part.items() if key != field}
        for broken, message in (({**part, field: None}, 'expected'), (without, 'missing')):
            answer = broken if holder is None else {**POST_CARD, holder: [part, broken]}
            with pytest.raises(PageAnswerError, match=f'^{field}: {message}'):
                read_post_card(answer)


SUGGESTION = {'href': '/jobs/search-results/?geoId=90009885', 'text': 'Rome, Latium, Italy'}


def test_suggestions_are_read_as_the_page_gave_them() -> None:
    assert list(read_suggestions([SUGGESTION])) == [SUGGESTION]


def test_an_empty_list_holds_no_suggestion() -> None:
    assert list(read_suggestions([])) == []


def test_the_picker_state_is_read_as_the_page_gave_it() -> None:
    state = read_picker_state({'editor_text': 'Rome\n', 'suggestions': [SUGGESTION]})

    assert state.editor_text == 'Rome\n'
    assert state.suggestions is not None
    assert list(state.suggestions) == [SUGGESTION]


def test_a_picker_not_on_the_page_reads_as_absent() -> None:
    state = read_picker_state({'editor_text': None, 'suggestions': None})

    assert state.editor_text is None
    assert state.suggestions is None


@pytest.mark.parametrize(
    'answer, field',
    [
        (None, 'picker state'),
        ({'suggestions': []}, 'editor_text'),
        ({'editor_text': ''}, 'suggestions'),
        ({'editor_text': 1, 'suggestions': []}, 'editor_text'),
        ({'editor_text': '', 'suggestions': {}}, 'suggestions'),
    ],
)
def test_the_picker_state_names_its_wrong_field(answer: object, field: str) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_picker_state(answer)


@pytest.mark.parametrize('suggestion', [{}, {'href': None, 'text': None}])
def test_a_suggestion_without_a_link_or_text_is_empty(suggestion: object) -> None:
    assert list(read_suggestions([suggestion])) == [{'href': '', 'text': ''}]


@pytest.mark.parametrize('field', SUGGESTION)
def test_a_suggestion_names_its_wrong_field(field: str) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: expected a string, found int'):
        list(read_suggestions([{**SUGGESTION, field: 1}]))


def test_a_malformed_suggestion_after_the_pick_is_not_read() -> None:
    suggestion = {
        **SUGGESTION,
        'href': f'{SUGGESTION["href"]}&origin=JOB_SEARCH_PAGE_LOCATION_AUTOCOMPLETE',
    }
    assert first_suggestion(read_suggestions([suggestion, {'href': 1}])) == PickedLocation(
        geo_id='90009885', label='Rome, Latium, Italy'
    )


@pytest.mark.parametrize('answer', [[1795614876986.7, 0], [1795614876986, 2]])
def test_the_refused_requests_of_a_document_are_read(answer: list[float]) -> None:
    assert read_throttle_reading(answer) == tuple(answer)


@pytest.mark.parametrize(
    'answer, field',
    [
        ([None, 0], 'timeOrigin'),
        ([1795614876986.7, '0'], 'refused requests'),
        ([1795614876986.7, True], 'refused requests'),
        ([1795614876986.7], 'resource timings'),
        ('0', 'resource timings'),
    ],
)
def test_the_refused_requests_of_a_document_name_their_wrong_field(
    answer: object, field: str
) -> None:
    with pytest.raises(PageAnswerError, match=f'^{field}: '):
        read_throttle_reading(answer)


def test_a_response_status_names_itself_when_it_is_no_number() -> None:
    assert as_int(429, 'responseStatus') == 429
    with pytest.raises(PageAnswerError, match='responseStatus: expected an integer, found str'):
        as_int('429', 'responseStatus')


@pytest.mark.parametrize(
    'answer, state', [('details', 'details'), ('not-found', 'not-found'), (None, None)]
)
def test_the_state_of_a_single_job_page_is_read(answer: object, state: str | None) -> None:
    assert read_single_job_state(answer) == state


def test_the_state_of_a_single_job_page_names_itself_when_unknown() -> None:
    with pytest.raises(PageAnswerError, match=r'single job state: .* found True'):
        read_single_job_state(True)
