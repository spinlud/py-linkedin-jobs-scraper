import asyncio

import pytest

from linkedin_jobs_scraper.utils.location_picker import (
    applied_location_name,
    is_worldwide,
    location_matches,
    read_applied_location,
)
from tests.unit.test_job_events import install_fake_clock


class LabelPage:
    """A page whose location control answers each of `labels` in turn, the last one ever after."""

    def __init__(self, *labels: object) -> None:
        self.labels = list(labels)

    async def evaluate(self, _script: str, _arg: object = None) -> object:
        return self.labels.pop(0) if len(self.labels) > 1 else self.labels[0]


@pytest.mark.parametrize('misread', [1, ['Location Italy']])
def test_a_control_label_read_wrong_is_read_again(
    monkeypatch: pytest.MonkeyPatch, misread: object
) -> None:
    install_fake_clock(monkeypatch)
    page = LabelPage(misread, 'Location Italy')

    assert asyncio.run(read_applied_location(page)) == 'Italy'  # type: ignore[arg-type]  # a fake page


def test_a_control_label_never_read_names_no_location(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_clock(monkeypatch)

    assert asyncio.run(read_applied_location(LabelPage(1))) == ''  # type: ignore[arg-type]  # a fake page


@pytest.mark.parametrize(
    'label, name',
    [
        ('Location San Francisco Bay Area', 'San Francisco Bay Area'),
        ('Location Italy', 'Italy'),
        ('  Location Germany ', 'Germany'),
        ('Location ', ''),
        ('', ''),
        (None, ''),
        ('Something else', ''),
    ],
)
def test_applied_location_name_strips_the_control_prefix(label: str | None, name: str) -> None:
    assert applied_location_name(label) == name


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
