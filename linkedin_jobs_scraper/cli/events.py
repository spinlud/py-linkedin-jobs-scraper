"""Wire scraper events to the CLI output writer and to stderr feedback.

DATA and POST_DATA are routed to the output writer (stdout, owned by output.py). Every other event
becomes human feedback on stderr through a Feedback object that also records the
outcomes main() turns into an exit code.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, TextIO

from ..events import (
    EventBegin,
    EventData,
    EventMetrics,
    EventNotFound,
    EventPostData,
    Events,
    EventSession,
)
from ..utils.browser import parse_proxy
from .color import Colorizer, color_enabled
from .mapping import describe_locations
from .output import Writer
from .spinner import Spinner

if TYPE_CHECKING:
    from ..linkedin_scraper import LinkedinScraper
    from .args import CliConfig

# Left-hand label column width for the pre-run summary.
_ANNOUNCE_LABEL_WIDTH = 11

# Stands for a location left empty, which searches wherever the account's search was last
ACCOUNT_LOCATION_LABEL = "(account's current location)"


class Feedback:
    """Renders scraper lifecycle events onto a diagnostics stream and records outcomes.

    Informational events (BEGIN, METRICS progress, END summary, SESSION_REFRESHED) obey
    --quiet; ERROR, NOT_FOUND, the session failure line and the unloaded job line always
    print. DATA and POST_DATA print nothing here: the writer owns them, and they are only recorded.
    INVALID_SESSION only records the outcome: main() prints the single session failure line through
    report_invalid_session once it knows the reason. Per-job METRICS drive the animated
    spinner's label; every standalone line is printed with the spinner cleared.

    The subcommand decides what there is to say: a search of posts has no location and no total.
    """

    def __init__(
        self,
        quiet: bool,
        stream: TextIO,
        colorizer: Colorizer,
        spinner: Spinner,
        subcommand: str,
    ) -> None:
        self._quiet = quiet
        self._stream = stream
        self._color = colorizer
        self._spinner = spinner
        self._subcommand = subcommand
        self._metrics: EventMetrics | None = None
        self._sections = 0
        self._location_summaries: list[tuple[str, EventMetrics | None]] = []
        self._current_location: str | None = None
        self.invalid_session = False
        self.not_found = False
        self.had_error = False
        self.delivered = False

    @staticmethod
    def _format_metrics(metrics: EventMetrics) -> str:
        return (
            f'processed={metrics.processed} failed={metrics.failed} '
            f'missed={metrics.missed} skipped={metrics.skipped} '
            f'throttled={metrics.throttled} pace={metrics.pace}s'
        )

    @staticmethod
    def _format_location_metrics(metrics: EventMetrics) -> str:
        """Per-location counters only; throttled/pace are account-wide and reported once."""
        return (
            f'processed={metrics.processed} failed={metrics.failed} '
            f'missed={metrics.missed} skipped={metrics.skipped}'
        )

    def _println(self, text: str) -> None:
        """Print a standalone line with the animated spinner cleared under its lock."""
        with self._spinner.pause():
            self._stream.write(text + '\n')
            self._stream.flush()

    @staticmethod
    def _on_off(value: bool) -> str:
        return 'on' if value else 'off'

    def _row(self, label: str, value: str) -> str:
        """Format one aligned summary row: a dim left label followed by its value."""
        padded = label.ljust(_ANNOUNCE_LABEL_WIDTH)
        return '   ' + self._color.dim(padded) + value

    def _format_locations(self, config: CliConfig) -> str:
        return ', '.join(label or ACCOUNT_LOCATION_LABEL for label in describe_locations(config))

    @staticmethod
    def _format_begin_location(requested: str, resolved: str) -> str:
        """The requested location, followed by the one LinkedIn applied when that differs.
        A numeric location is a geoId and reads as 'geoId:<id>', as on the summary row."""
        if requested.isdigit():
            requested = f'geoId:{requested}'
        if not resolved or resolved.lower() == requested.lower():
            return requested or ACCOUNT_LOCATION_LABEL
        if not requested:
            return resolved
        return f'{requested} → {resolved}'

    def _format_filters(self, config: CliConfig) -> str:
        segments: list[str] = []
        if config.time is not None:
            segments.append(f'time={config.time}')
        if config.company_jobs_url is not None:
            segments.append(f'company-jobs-url={config.company_jobs_url}')
        if config.company_id is not None:
            segments.append(f'company-id={config.company_id}')
        if config.type:
            segments.append(f'type={",".join(config.type)}')
        if config.experience:
            segments.append(f'experience={",".join(config.experience)}')
        if config.workplace:
            segments.append(f'workplace={",".join(config.workplace)}')
        if config.easy_apply:
            segments.append('easy-apply')
        if config.under_10_applicants:
            segments.append('under-10-applicants')
        if config.verified:
            segments.append('verified')
        return ' '.join(segments)

    @staticmethod
    def _format_post_filters(config: CliConfig) -> str:
        segments = ['all-posts' if config.all_posts else 'job-posts-only', f'sort={config.sort}']
        if config.time is not None:
            segments.append(f'time={config.time}')
        if config.author_title is not None:
            segments.append(f'author-title={config.author_title}')
        if config.author_company_id:
            segments.append(f'author-company-id={",".join(config.author_company_id)}')
        return ' '.join(segments)

    def _format_options(self, config: CliConfig) -> str:
        return (
            f'apply-link={self._on_off(config.apply_link)} '
            f'skip-promoted={self._on_off(config.skip_promoted_jobs)} '
            f'page-offset={config.page_offset}'
        )

    def _format_driver(self, config: CliConfig) -> str:
        parts = [
            f'headless={self._on_off(not config.no_headless)}',
            f'slow-mo={config.slow_mo}s',
            f'adaptive={self._on_off(not config.no_adaptive_slow_mo)}',
        ]
        if config.chrome_user_data_dir:
            parts.append(f'profile={config.chrome_user_data_dir}')
        if config.chrome_path:
            parts.append(f'chrome={config.chrome_path}')
        if config.proxy:
            # The scraper has already parsed the URL, so this does not raise
            parts.append(f'proxy={parse_proxy(config.proxy)["server"]}')
        return ' '.join(parts)

    def _title(self, text: str) -> str:
        return '🔍 ' + self._color.cyan(self._color.bold(text))

    def announce(self, config: CliConfig, session: str | None = None) -> None:
        """Print a compact, aligned summary of what is about to run, to the diagnostics stream.

        :param session: str | None where the run's session comes from, as
            SessionSource.summary renders it; the row is omitted when None
        """
        if self._quiet:
            return
        if self._subcommand == 'job':
            self._println(self._title(f'job {config.url_or_id}'))
            self._println(self._row('options', f'apply-link={self._on_off(config.apply_link)}'))
            self._println(self._row('driver', self._format_driver(config)))
            if session is not None:
                self._println(self._row('session', session))
            return

        self._println(self._title(config.query or '(no keywords)'))
        if self._subcommand == 'posts':
            self._println(self._row('limit', str(config.limit)))
            self._println(self._row('filters', self._format_post_filters(config)))
        else:
            self._println(self._row('locations', self._format_locations(config)))
            self._println(self._row('limit', str(config.limit)))
            filters = self._format_filters(config)
            if filters:
                self._println(self._row('filters', filters))
            self._println(self._row('options', self._format_options(config)))
        self._println(self._row('driver', self._format_driver(config)))
        if session is not None:
            self._println(self._row('session', session))

    def on_begin(self, begin: EventBegin) -> None:
        if self._subcommand == 'posts':
            if not self._quiet:
                self._spinner.set_label('searching…')
            return

        # Snapshot the location that just finished before advancing. This bookkeeping runs
        # regardless of --quiet; only the printing below is gated.
        if self._current_location is not None:
            self._location_summaries.append((self._current_location, self._metrics))
            self._metrics = None

        location = self._format_begin_location(begin.location, begin.resolved_location)
        self._current_location = location

        if self._quiet:
            self._sections += 1
            return
        # Margin before every section but the first
        if self._sections > 0:
            self._println('')
        self._sections += 1

        if begin.total is None:
            count = 'results: unknown total'
        else:
            noun = 'result' if begin.total == 1 and not begin.total_capped else 'results'
            count = f'{begin.total}{"+" if begin.total_capped else ""} {noun}'
        self._println('📍 ' + self._color.cyan(self._color.bold(location)) + '   ' + count)
        self._spinner.set_label('searching…')

    def on_metrics(self, metrics: EventMetrics) -> None:
        self._metrics = metrics
        if self._quiet:
            return
        self._spinner.set_label(self._format_metrics(metrics))

    @staticmethod
    def _headline(message: str) -> str:
        """The first non-empty line of an ERROR message, whose traceback the library logs.

        An exception without a message leaves only its traceback, whose last line names it.
        """
        lines = [line.strip() for line in message.splitlines() if line.strip()]
        if not lines:
            return message
        if lines[0] == 'Traceback (most recent call last):':
            return lines[-1]
        return lines[0]

    def _print_error(self, message: str) -> None:
        self._println('❌ ' + self._color.red(f'error: {message}'))

    def on_error(self, message: str) -> None:
        self.had_error = True
        self._print_error(self._headline(message))

    # ruff: ignore[ARG002] a callback of this event takes its value
    def on_data(self, data: EventData | EventPostData) -> None:
        self.delivered = True

    # ruff: ignore[ARG002] a callback of this event takes its value
    def on_session_refreshed(self, session: EventSession) -> None:
        if self._quiet:
            return
        self._println('session refreshed')

    def on_not_found(self, not_found: EventNotFound) -> None:
        self.not_found = True
        self._println('⚠️ ' + self._color.yellow(f'job not found: {not_found.job_id}'))

    def on_invalid_session(self) -> None:
        self.invalid_session = True

    def report_invalid_session(self, reason: str | None = None) -> None:
        """Print the one session failure line, carrying the reason when there is one.

        :param reason: str | None why the session is unusable, typically the
            InvalidCookieException message; empty or None prints the generic line
        """
        message = reason or 'session invalid or refused'
        self._print_error(message)

    def report_unloaded_job(self, job_id: str) -> None:
        """Print the line for a single job that was neither delivered nor ruled out."""
        self._print_error(f'could not load job {job_id}')

    def on_end(self) -> None:
        self._spinner.stop()
        if self._quiet:
            return

        # Flush the final location's snapshot.
        if self._current_location is not None:
            self._location_summaries.append((self._current_location, self._metrics))

        if len(self._location_summaries) <= 1:
            if self._location_summaries:
                metrics = self._location_summaries[0][1]
            else:
                metrics = self._metrics
            self._println('done: ' + self._format_metrics(metrics or EventMetrics()))
            self._println('')
            return

        self._render_location_summary()
        self._println('')

    def _render_location_summary(self) -> None:
        """Print a per-location breakdown plus a summed total row."""
        pad_width = max(len(label) for label, _ in [*self._location_summaries, ('total', None)])
        self._println('done:')
        for label, metrics in self._location_summaries:
            resolved = metrics or EventMetrics()
            self._println(
                self._row_padded(label, pad_width, self._format_location_metrics(resolved))
            )

        total = EventMetrics()
        last_non_none: EventMetrics | None = None
        for _, metrics in self._location_summaries:
            if metrics is None:
                continue
            total.processed += metrics.processed
            total.failed += metrics.failed
            total.missed += metrics.missed
            total.skipped += metrics.skipped
            last_non_none = metrics
        if last_non_none is not None:
            total.throttled = last_non_none.throttled
            total.pace = last_non_none.pace
        self._println(self._row_padded('total', pad_width, self._format_metrics(total)))

    def _row_padded(self, label: str, pad_width: int, value: str) -> str:
        """Like _row but with a caller-computed label pad width for summary alignment."""
        padded = label.ljust(pad_width)
        return '   ' + self._color.dim(padded) + ' ' + value


def create_feedback(config: CliConfig, spinner: Spinner) -> Feedback:
    """Build the stderr Feedback, keying colour off stderr being a tty."""
    colorizer = Colorizer(color_enabled(config.no_color, sys.stderr))
    return Feedback(config.quiet, sys.stderr, colorizer, spinner, config.subcommand)


def register_events(scraper: LinkedinScraper, writer: Writer, feedback: Feedback) -> None:
    """Route DATA and POST_DATA to the output writer and every event to the feedback object."""
    scraper.on(Events.DATA, writer.write)
    scraper.on(Events.DATA, feedback.on_data)
    scraper.on(Events.POST_DATA, writer.write)
    scraper.on(Events.POST_DATA, feedback.on_data)
    scraper.on(Events.BEGIN, feedback.on_begin)
    scraper.on(Events.METRICS, feedback.on_metrics)
    scraper.on(Events.ERROR, feedback.on_error)
    scraper.on(Events.SESSION_REFRESHED, feedback.on_session_refreshed)
    scraper.on(Events.NOT_FOUND, feedback.on_not_found)
    scraper.on(Events.INVALID_SESSION, feedback.on_invalid_session)
    scraper.on(Events.END, feedback.on_end)
