import asyncio

import pytest

from linkedin_jobs_scraper.utils.location_picker import (
    READ_CONTROL_TEXT_SCRIPT,
    is_worldwide,
    location_matches,
    read_applied_location,
)
from tests.unit.test_job_events import FakePage, install_fake_clock


class ControlPage(FakePage):
    """A results page whose location control answers each of `texts` in turn, the last one ever after."""

    def __init__(self, *texts: object) -> None:
        super().__init__()
        self.texts = list(texts)

    def answer(self, script: str, arg: object) -> object:
        if script == READ_CONTROL_TEXT_SCRIPT:
            return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return super().answer(script, arg)


@pytest.mark.parametrize('misread', [1, ['Italy']])
def test_a_control_text_read_wrong_is_read_again(
    monkeypatch: pytest.MonkeyPatch, misread: object
) -> None:
    install_fake_clock(monkeypatch)
    page = ControlPage(misread, 'Italy')

    assert asyncio.run(read_applied_location(page)) == 'Italy'  # type: ignore[arg-type]  # a fake page


def test_a_control_text_never_read_names_no_location(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_clock(monkeypatch)

    assert asyncio.run(read_applied_location(ControlPage(1))) == ''  # type: ignore[arg-type]  # a fake page


@pytest.mark.parametrize(
    'text, name',
    [
        # The control's paragraph as captured live, whatever the interface's language
        ('United States', 'United States'),
        ('San Francisco Bay Area', 'San Francisco Bay Area'),
        ('\n  Rome,\u00a0Latium,\tItaly \n', 'Rome, Latium, Italy'),
        ('   ', ''),
        ('', ''),
        (None, ''),
    ],
)
def test_the_applied_location_is_the_controls_text(text: str | None, name: str) -> None:
    applied = asyncio.run(read_applied_location(ControlPage(text), timeout=0))  # type: ignore[arg-type]  # a fake page

    assert applied == name


@pytest.mark.parametrize(
    'expected, applied',
    [
        ('San Francisco Bay Area', 'San Francisco Bay Area'),
        ('Rome, Latium, Italy', 'Rome'),
        ('Rome', 'Rome, Latium, Italy'),
        ('italy', 'Italy'),
    ],
)
def test_first_segment_matches_case_insensitively(expected: str, applied: str) -> None:
    assert location_matches(expected, applied)


@pytest.mark.parametrize(
    'expected, applied',
    [
        ('San Francisco Bay Area', 'Bengaluru, Karnataka, India'),
        ('Rome, Latium, Italy', 'Italy'),
        ('Rome', ''),
    ],
)
def test_different_first_segment_is_a_mismatch(expected: str, applied: str) -> None:
    assert not location_matches(expected, applied)


@pytest.mark.parametrize('name', ['Worldwide', 'worldwide', '  WORLDWIDE '])
def test_worldwide_is_recognised(name: str) -> None:
    assert is_worldwide(name)


@pytest.mark.parametrize('name', ['', 'Italy', 'Worldwide Italy'])
def test_other_names_are_not_worldwide(name: str) -> None:
    assert not is_worldwide(name)
