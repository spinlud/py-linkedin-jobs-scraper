"""Offline tests for CLI feedback, exit-code and colour logic.

No network, no browser, no credentials. The scraper is never run: main() is driven with
_dispatch replaced.
"""

from __future__ import annotations

import importlib
import io
from functools import partial

import pytest

from linkedin_jobs_scraper.cli.args import CliConfig
from linkedin_jobs_scraper.cli.color import Colorizer, color_enabled
from linkedin_jobs_scraper.cli.events import ACCOUNT_LOCATION_LABEL, Feedback
from linkedin_jobs_scraper.cli.main import compute_exit_code
from linkedin_jobs_scraper.cli.spinner import Spinner
from linkedin_jobs_scraper.events import (
    EventBegin,
    EventData,
    EventMetrics,
    EventNotFound,
    EventPostData,
    EventSession,
)
from linkedin_jobs_scraper.exceptions import InvalidCookieException

main_module = importlib.import_module('linkedin_jobs_scraper.cli.main')


class FakeStream(io.StringIO):
    """In-memory stream with a controllable tty flag."""

    def __init__(self, is_tty: bool = False) -> None:
        super().__init__()
        self._is_tty = is_tty

    def isatty(self) -> bool:
        return self._is_tty


def _disabled_spinner() -> Spinner:
    return Spinner(io.StringIO(), enabled=False)


def _feedback(
    quiet: bool,
    is_tty: bool = True,
    colorizer: Colorizer | None = None,
    subcommand: str = 'jobs',
) -> tuple[Feedback, FakeStream]:
    stream = FakeStream(is_tty=is_tty)
    color = colorizer if colorizer is not None else Colorizer(False)
    return Feedback(quiet, stream, color, _disabled_spinner(), subcommand), stream


def _metrics() -> EventMetrics:
    metrics = EventMetrics()
    metrics.processed = 3
    return metrics


# --- feedback stream routing ---------------------------------------------


def test_feedback_writes_to_injected_stream_not_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=42))
    feedback.on_metrics(_metrics())
    feedback.on_end()

    assert '42' in stream.getvalue()
    assert 'processed=3' in stream.getvalue()
    assert capsys.readouterr().out == ''


def test_quiet_suppresses_informational_events() -> None:
    feedback, stream = _feedback(quiet=True)
    feedback.on_begin(EventBegin(total=42))
    feedback.on_metrics(_metrics())
    feedback.on_session_refreshed(EventSession(li_at='cookie'))
    feedback.on_end()

    assert stream.getvalue() == ''


def test_session_refreshed_prints_notice_without_token() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_session_refreshed(EventSession(li_at='secret-token'))

    output = stream.getvalue()
    assert 'session refreshed' in output
    assert 'secret-token' not in output
    assert 'li_at' not in output


def test_quiet_still_emits_and_records_error_states() -> None:
    feedback, stream = _feedback(quiet=True)
    feedback.on_error('boom')
    feedback.on_not_found(EventNotFound(job_id='999'))
    feedback.on_invalid_session()
    feedback.report_invalid_session('No session available: no profile.')

    output = stream.getvalue()
    assert 'boom' in output
    assert '999' in output
    assert '❌ error: No session available: no profile.' in output
    assert feedback.not_found is True
    assert feedback.invalid_session is True


# --- per-section begin opener --------------------------------------------


def test_begin_prints_location_and_count() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=200, location='London'))

    assert '📍 London   200 results' in stream.getvalue()


@pytest.mark.parametrize(
    ('total', 'capped', 'count'),
    [
        (1, False, '1 result'),
        (0, False, '0 results'),
        (2, False, '2 results'),
        (1, True, '1+ results'),
    ],
)
def test_begin_counts_one_exact_result_in_the_singular(
    total: int, capped: bool, count: str
) -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=total, total_capped=capped, location='London'))

    assert stream.getvalue().splitlines()[-1] == f'📍 London   {count}'


def test_begin_prints_capped_total_with_plus() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=99, total_capped=True, location='London'))

    assert '📍 London   99+ results' in stream.getvalue()


def test_begin_shows_the_resolved_location_when_it_differs() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(
        EventBegin(
            total=99,
            total_capped=True,
            location='San Franci',
            resolved_location='San Francisco Bay Area',
        )
    )

    assert '📍 San Franci → San Francisco Bay Area   99+ results' in stream.getvalue()


@pytest.mark.parametrize('resolved', ['London', 'london', ''])
def test_begin_shows_one_name_when_resolved_adds_nothing(resolved: str) -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=200, location='London', resolved_location=resolved))

    assert '📍 London   200 results' in stream.getvalue()


def test_begin_without_a_location_shows_the_resolved_one() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=10, resolved_location='Italy'))

    assert '📍 Italy   10 results' in stream.getvalue()


def test_begin_without_any_location_names_the_account_location() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=42))

    assert f'📍 {ACCOUNT_LOCATION_LABEL}   42 results' in stream.getvalue()


def test_begin_labels_a_numeric_location_as_a_geo_id() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=10, location='103350119', resolved_location='Italy'))

    assert '📍 geoId:103350119 → Italy   10 results' in stream.getvalue()


def test_begin_unknown_total_with_location() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=None, location='Berlin'))

    assert '📍 Berlin   results: unknown total' in stream.getvalue()


def test_begin_takes_its_location_from_the_event_and_blanks_between_sections() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=10, location='London'))
    feedback.on_begin(EventBegin(total=20, location='Berlin'))
    lines = stream.getvalue().split('\n')

    assert lines[0] == '📍 London   10 results'
    # A single blank line precedes the second section, not the first.
    assert lines[1] == ''
    assert lines[2] == '📍 Berlin   20 results'


def test_begin_after_a_skipped_location_names_its_own_location() -> None:
    # A skipped location (no match, Worldwide, a mismatch) emits no BEGIN, so the sections
    # that follow must not be paired with the requested locations by position.
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=10, location='Germany', resolved_location='Germany'))
    feedback.on_begin(EventBegin(total=20, location='Rome', resolved_location='Rome'))
    lines = [line for line in stream.getvalue().split('\n') if line]

    assert lines == ['📍 Germany   10 results', '📍 Rome   20 results']


def test_error_lines_carry_emoji_prefixes() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_error('boom')
    feedback.on_not_found(EventNotFound(job_id='999'))
    feedback.report_invalid_session()

    output = stream.getvalue()
    assert '❌ error: boom' in output
    assert '⚠️ job not found: 999' in output
    assert '❌ error: session invalid or refused' in output


def test_invalid_session_event_records_without_printing() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_invalid_session()

    assert feedback.invalid_session is True
    assert stream.getvalue() == ''


@pytest.mark.parametrize('reason', [None, ''])
def test_invalid_session_report_falls_back_to_generic_line(reason: str | None) -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.report_invalid_session(reason)

    assert stream.getvalue() == '❌ error: session invalid or refused\n'


def test_invalid_session_report_carries_reason() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.report_invalid_session('LinkedIn refused every session available.')

    assert stream.getvalue() == '❌ error: LinkedIn refused every session available.\n'


def test_end_prints_blank_line_after_done() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_metrics(_metrics())
    feedback.on_end()

    lines = stream.getvalue().split('\n')
    # The done line, then a blank line, then the trailing newline split.
    done_index = next(i for i, line in enumerate(lines) if line.startswith('done:'))
    assert lines[done_index + 1] == ''


def test_end_without_metrics_still_has_blank_margin() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_end()

    # With no metrics captured the summary renders a zeroed single line.
    assert stream.getvalue() == (
        'done: processed=0 failed=0 missed=0 skipped=0 throttled=0 pace=0.0s\n\n'
    )


def _metrics_processed(count: int) -> EventMetrics:
    metrics = EventMetrics()
    metrics.processed = count
    return metrics


def test_end_multi_location_summary_breaks_down_and_totals() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_begin(EventBegin(total=100, location='United States'))
    feedback.on_metrics(_metrics_processed(10))
    feedback.on_begin(EventBegin(total=50, location='Remote'))
    feedback.on_metrics(_metrics_processed(10))
    feedback.on_end()

    output = stream.getvalue()
    assert 'United States' in output
    assert 'Remote' in output
    assert 'total' in output
    # The total sums the per-location processed counts.
    assert 'processed=20' in output


# --- pre-run announcement -------------------------------------------------


_jobs_config = partial(CliConfig, subcommand='jobs')


def test_announce_summarizes_jobs_run() -> None:
    feedback, stream = _feedback(quiet=False)
    config = _jobs_config(
        query='backend engineer',
        location=['London', 'Berlin'],
        limit=3,
        time='past-week',
        experience=['mid-senior'],
    )
    feedback.announce(config)
    output = stream.getvalue()

    assert '🔍 backend engineer' in output
    assert 'London, Berlin' in output
    assert 'limit' in output
    assert '3' in output
    assert 'time=past-week' in output
    assert 'experience=mid-senior' in output
    assert 'headless=on' in output
    assert 'adaptive=on' in output


def test_announce_omits_filters_line_when_none_set() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.announce(_jobs_config(query='python'))
    output = stream.getvalue()

    assert 'filters' not in output
    # No location given searches the account's current location
    assert "(account's current location)" in output


def test_announce_shows_geo_ids_and_profile() -> None:
    feedback, stream = _feedback(quiet=False)
    config = _jobs_config(query='python', geo_id=['12345'], chrome_user_data_dir='/tmp/profile')
    feedback.announce(config)
    output = stream.getvalue()

    assert 'geoId:12345' in output
    assert 'profile=/tmp/profile' in output


def test_announce_for_single_job_subcommand() -> None:
    feedback, stream = _feedback(quiet=False, subcommand='job')
    config = CliConfig(subcommand='job', url_or_id='4012345678', apply_link=True)
    feedback.announce(config)
    output = stream.getvalue()

    assert '🔍 job 4012345678' in output
    assert 'apply-link=on' in output
    assert 'headless=on' in output


def test_announce_is_silent_when_quiet() -> None:
    feedback, stream = _feedback(quiet=True)
    feedback.announce(_jobs_config(query='python'))
    assert stream.getvalue() == ''


def test_announce_without_color_has_no_escapes_but_keeps_emoji() -> None:
    feedback, stream = _feedback(quiet=False, colorizer=Colorizer(False))
    feedback.announce(_jobs_config(query='python'))
    output = stream.getvalue()

    assert '\x1b[' not in output
    assert '🔍' in output


def test_announce_with_color_wraps_query_and_labels() -> None:
    feedback, stream = _feedback(quiet=False, colorizer=Colorizer(True))
    feedback.announce(_jobs_config(query='python'))
    output = stream.getvalue()

    # Emoji is outside the colour envelope; ANSI codes are present when enabled.
    assert '🔍' in output
    assert '\x1b[' in output


# --- exit-code precedence -------------------------------------------------


@pytest.mark.parametrize(
    ('outcomes', 'expected'),
    [
        ({}, 0),
        ({'raised_other': True}, 1),
        ({'had_error': True}, 1),
        ({'unloaded_job': True}, 1),
        ({'not_found': True}, 3),
        ({'not_found': True, 'had_error': True}, 3),
        ({'not_found': True, 'raised_other': True}, 3),
        ({'invalid_session': True}, 2),
        ({'raised_invalid_cookie': True}, 2),
        ({'invalid_session': True, 'not_found': True}, 2),
        ({'invalid_session': True, 'had_error': True}, 2),
        ({'raised_invalid_cookie': True, 'unloaded_job': True}, 2),
    ],
)
def test_exit_code_precedence(outcomes: dict[str, bool], expected: int) -> None:
    flags = {
        'raised_invalid_cookie': False,
        'invalid_session': False,
        'not_found': False,
        'raised_other': False,
        'had_error': False,
        'unloaded_job': False,
    }
    assert compute_exit_code(**{**flags, **outcomes}) == expected


# --- error and data tracking ----------------------------------------------


def test_no_error_and_no_data_are_recorded_before_any_event() -> None:
    feedback, _stream = _feedback(quiet=True)

    assert (feedback.had_error, feedback.delivered) == (False, False)


def test_error_records_the_outcome() -> None:
    feedback, _stream = _feedback(quiet=True)
    feedback.on_error('boom')

    assert feedback.had_error is True


def test_data_records_delivery_without_printing() -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_data(EventData(job_id='4438239210'))

    assert feedback.delivered is True
    assert stream.getvalue() == ''


TRACEBACK = (
    'Traceback (most recent call last):\n'
    '  File "linkedin_scraper.py", line 1, in _run\n'
    '    await page.goto(url)\n'
)


@pytest.mark.parametrize(
    ('message', 'headline'),
    [
        ('boom', 'boom'),
        (
            'net::ERR_PROXY_CONNECTION_FAILED at https://www.linkedin.com/feed/\n'
            + TRACEBACK
            + 'patchright._impl._errors.Error: net::ERR_PROXY_CONNECTION_FAILED\n',
            'net::ERR_PROXY_CONNECTION_FAILED at https://www.linkedin.com/feed/',
        ),
        ('\n\n  first  \nsecond\n', 'first'),
        # An exception without a message: the library sends only its traceback
        ('\n' + TRACEBACK + 'TimeoutError\n', 'TimeoutError'),
    ],
)
def test_error_prints_only_the_headline(message: str, headline: str) -> None:
    feedback, stream = _feedback(quiet=False)
    feedback.on_error(message)

    assert stream.getvalue() == f'❌ error: {headline}\n'


@pytest.mark.parametrize('quiet', [False, True])
def test_unloaded_job_line_prints_even_when_quiet(quiet: bool) -> None:
    feedback, stream = _feedback(quiet=quiet)
    feedback.report_unloaded_job('4438239210')

    assert stream.getvalue() == '❌ error: could not load job 4438239210\n'


# --- colour gating --------------------------------------------------------


def test_color_disabled_by_no_color_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('NO_COLOR', raising=False)
    assert color_enabled(True, FakeStream(is_tty=True)) is False


def test_color_disabled_by_no_color_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('NO_COLOR', '1')
    assert color_enabled(False, FakeStream(is_tty=True)) is False


def test_color_disabled_when_not_a_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('NO_COLOR', raising=False)
    assert color_enabled(False, FakeStream(is_tty=False)) is False


def test_color_enabled_when_all_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('NO_COLOR', raising=False)
    assert color_enabled(False, FakeStream(is_tty=True)) is True


# --- session failure line from main() --------------------------------------


def _error_lines(text: str) -> list[str]:
    return [line for line in text.split('\n') if 'error' in line]


REFUSAL_MESSAGE = (
    'LinkedIn refused every session available and would not issue another. '
    'Check the documentation on how to obtain a valid session cookie.'
)


@pytest.mark.parametrize('quiet', [False, True])
def test_main_prints_one_line_with_refusal_reason(
    quiet: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_config: CliConfig, _writer: object, feedback: Feedback, _spinner: object) -> None:
        feedback.on_invalid_session()
        raise InvalidCookieException(REFUSAL_MESSAGE)

    monkeypatch.setattr(main_module, '_dispatch', refuse)
    argv = ['jobs', 'engineer', '--limit', '1', '--no-color']
    if quiet:
        argv.insert(0, '--quiet')

    exit_code = main_module.main(argv)
    captured = capsys.readouterr()

    assert exit_code == 2
    assert _error_lines(captured.err) == [f'❌ error: {REFUSAL_MESSAGE}']


@pytest.mark.parametrize('error', [None, InvalidCookieException()])
def test_main_falls_back_to_generic_line_without_reason(
    error: InvalidCookieException | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(_config: CliConfig, _writer: object, feedback: Feedback, _spinner: object) -> None:
        feedback.on_invalid_session()
        if error is not None:
            raise error

    monkeypatch.setattr(main_module, '_dispatch', refuse)

    exit_code = main_module.main(['job', '123456789', '--no-color'])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert _error_lines(captured.err) == ['❌ error: session invalid or refused']


# --- posts ----------------------------------------------------------------


_posts_config = partial(CliConfig, subcommand='posts')


def _rows(output: str) -> dict[str, str]:
    """The summary rows under the title, by label."""
    rows = (line.split(maxsplit=1) for line in output.splitlines()[1:])
    return dict(rows)


def test_announce_posts_always_shows_the_filters_and_no_job_row() -> None:
    feedback, stream = _feedback(quiet=False, subcommand='posts')
    feedback.announce(_posts_config(query='engineer'), 'the default profile')
    output = stream.getvalue()

    assert output.startswith('🔍 engineer\n')
    rows = _rows(output)
    assert list(rows) == ['limit', 'filters', 'driver', 'session']
    assert rows['limit'] == '25'
    assert rows['filters'] == 'job-posts-only sort=latest'


def test_announce_posts_shows_every_active_filter() -> None:
    feedback, stream = _feedback(quiet=False, subcommand='posts')
    feedback.announce(
        _posts_config(
            query='engineer',
            all_posts=True,
            sort='top',
            time='week',
            author_title='Recruiter',
            author_company_id=['1001', '1002'],
        )
    )

    assert _rows(stream.getvalue())['filters'] == (
        'all-posts sort=top time=week author-title=Recruiter author-company-id=1001,1002'
    )


def test_announce_posts_is_silent_when_quiet() -> None:
    feedback, stream = _feedback(quiet=True, subcommand='posts')
    feedback.announce(_posts_config(query='engineer'))

    assert stream.getvalue() == ''


def test_a_posts_run_reports_its_metrics_and_neither_location_nor_total() -> None:
    feedback, stream = _feedback(quiet=False, subcommand='posts')
    feedback.on_begin(EventBegin())
    assert stream.getvalue() == ''

    feedback.on_metrics(_metrics())
    feedback.on_data(EventPostData(author_name='Ada Example'))
    feedback.on_end()

    assert feedback.delivered is True
    assert stream.getvalue() == (
        'done: processed=3 failed=0 missed=0 skipped=0 throttled=0 pace=0.0s\n\n'
    )
