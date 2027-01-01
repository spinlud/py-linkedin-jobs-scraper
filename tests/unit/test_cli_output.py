"""Offline tests for CLI output writers (linkedin_jobs_scraper.cli.output).

Writers are driven directly with synthetic EventData: no network, no browser.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import re
import shutil
import sys
from functools import partial
from pathlib import Path

import pytest

from linkedin_jobs_scraper.cli import output as output_module
from linkedin_jobs_scraper.cli.args import CliConfig
from linkedin_jobs_scraper.cli.output import (
    INDEX_COLUMN_WIDTH,
    TABLE_DEFAULT_FIELDS,
    OutputConfigError,
    TableWriter,
    create_writer,
    resolve_fields,
    resolve_format,
)
from linkedin_jobs_scraper.cli.spinner import Spinner
from linkedin_jobs_scraper.events import EventData, EventPostData, HiringTeamMember

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def _disabled_spinner() -> Spinner:
    """A no-op spinner so writer output is captured verbatim in tests."""
    return Spinner(io.StringIO(), enabled=False)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub('', text)


class FakeTty:
    """Minimal stdout stand-in whose tty-ness is fixed."""

    def __init__(self, is_tty: bool) -> None:
        self._is_tty = is_tty

    def isatty(self) -> bool:
        return self._is_tty


_config = partial(CliConfig, subcommand='jobs')


def _sample_record() -> EventData:
    return EventData(
        query='python',
        location='Remote',
        job_id='123',
        job_index=0,
        link='https://example.com/jobs/view/123',
        apply_link='',
        title='Engineer, Backend',
        company='Acme, "Inc"',
        company_link='',
        company_employee_count='',
        company_img_link='',
        place='New York',
        description='line one,\n\ttabbed "quoted" line two',
        description_html='',
        date='2026-08-21',
        date_text='1 day ago',
        insights=['Remote', 'Full-time'],
    )


def _set_stdout_tty(monkeypatch: pytest.MonkeyPatch, is_tty: bool) -> None:
    monkeypatch.setattr(sys, 'stdout', FakeTty(is_tty))


# --- format resolution ---------------------------------------------------


def test_explicit_format_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_stdout_tty(monkeypatch, True)
    assert resolve_format(_config(out_format='csv')) == 'csv'


def test_format_from_extension() -> None:
    assert resolve_format(_config(out_path='x.csv')) == 'csv'
    assert resolve_format(_config(out_path='x.json')) == 'json'
    assert resolve_format(_config(out_path='x.txt')) == 'jsonl'


def test_format_from_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_stdout_tty(monkeypatch, True)
    assert resolve_format(_config()) == 'table'
    _set_stdout_tty(monkeypatch, False)
    assert resolve_format(_config()) == 'jsonl'


def test_table_downgrades_to_jsonl_for_file() -> None:
    assert resolve_format(_config(out_format='table', out_path='out.txt')) == 'jsonl'


# --- jsonl ----------------------------------------------------------------


def test_jsonl_lines_are_valid_json_and_collapse_newlines(tmp_path: Path) -> None:
    path = tmp_path / 'out.jsonl'
    writer = create_writer(_config(out_path=str(path)), _disabled_spinner())
    writer.begin()
    writer.write(_sample_record())
    writer.end()

    lines = path.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert '\n' not in record['description']
    assert '\t' not in record['description']
    assert record['insights'] == ['Remote', 'Full-time']


# --- json -----------------------------------------------------------------


def test_json_output_is_an_array(tmp_path: Path) -> None:
    path = tmp_path / 'out.json'
    writer = create_writer(_config(out_path=str(path)), _disabled_spinner())
    writer.begin()
    writer.write(_sample_record())
    writer.write(_sample_record())
    writer.end()

    parsed = json.loads(path.read_text(encoding='utf-8'))
    assert isinstance(parsed, list)
    assert len(parsed) == 2


def test_json_empty_is_empty_array(tmp_path: Path) -> None:
    path = tmp_path / 'out.json'
    writer = create_writer(_config(out_path=str(path)), _disabled_spinner())
    writer.begin()
    writer.end()

    assert json.loads(path.read_text(encoding='utf-8')) == []


# --- csv ------------------------------------------------------------------


def test_csv_header_and_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / 'out.csv'
    writer = create_writer(_config(out_path=str(path), all_fields=True), _disabled_spinner())
    writer.begin()
    writer.write(_sample_record())
    writer.end()

    with path.open(encoding='utf-8', newline='') as handle:
        rows = list(csv.reader(handle))

    header = rows[0]
    assert header == list(EventData._fields)
    row = dict(zip(header, rows[1], strict=True))
    # Insights joined by a pipe.
    assert row['insights'] == 'Remote|Full-time'
    # Comma and quotes survive the csv round-trip; newline collapsed by default.
    assert row['company'] == 'Acme, "Inc"'
    assert '\n' not in row['description']


def test_csv_raw_preserves_newline(tmp_path: Path) -> None:
    path = tmp_path / 'out.csv'
    writer = create_writer(
        _config(out_path=str(path), all_fields=True, raw=True), _disabled_spinner()
    )
    writer.begin()
    writer.write(_sample_record())
    writer.end()

    with path.open(encoding='utf-8', newline='') as handle:
        rows = list(csv.reader(handle))
    row = dict(zip(rows[0], rows[1], strict=True))
    assert '\n' in row['description']


# --- field selection ------------------------------------------------------


def test_structured_default_selects_all_fields() -> None:
    fields = resolve_fields(_config(), 'jsonl')
    assert fields == list(EventData._fields)
    assert len(fields) == 33


def test_table_default_selects_curated_fields() -> None:
    assert resolve_fields(_config(), 'table') == list(TABLE_DEFAULT_FIELDS)


def test_explicit_fields_selection() -> None:
    assert resolve_fields(_config(fields=['title', 'company']), 'jsonl') == ['title', 'company']


def test_unknown_field_raises() -> None:
    with pytest.raises(OutputConfigError):
        resolve_fields(_config(fields=['title', 'bogus']), 'jsonl')


# --- table layout ---------------------------------------------------------


def _fake_terminal_size(monkeypatch: pytest.MonkeyPatch, columns: int) -> None:
    monkeypatch.setattr(
        shutil,
        'get_terminal_size',
        lambda fallback=(80, 24): __import__('os').terminal_size((columns, 24)),
    )


def test_table_narrow_is_vertical(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_terminal_size(monkeypatch, 20)
    writer = create_writer(_config(out_format='table', no_color=True), _disabled_spinner())
    writer.begin()
    writer.write(_sample_record())
    writer.end()
    out = capsys.readouterr().out
    assert '── Job 1 ──' in out


def test_table_wide_is_columnar(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_terminal_size(monkeypatch, 200)
    writer = create_writer(_config(out_format='table', no_color=True), _disabled_spinner())
    writer.begin()
    writer.write(_sample_record())
    writer.end()
    out = capsys.readouterr().out
    assert '── Job 1 ──' not in out
    assert 'title' in out


def test_table_vertical_flag_forces_vertical(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_terminal_size(monkeypatch, 200)
    writer = create_writer(
        _config(out_format='table', vertical=True, no_color=True), _disabled_spinner()
    )
    writer.begin()
    writer.write(_sample_record())
    writer.end()
    out = capsys.readouterr().out
    assert '── Job 1 ──' in out


# --- table colours --------------------------------------------------------


def _color_writer(fields: list[str], use_color: bool) -> TableWriter:
    writer = TableWriter(
        fields=fields,
        raw=False,
        vertical=False,
        use_color=use_color,
        use_hyperlinks=False,
        spinner=_disabled_spinner(),
    )
    # Force a wide columnar layout without touching the terminal.
    writer._vertical = False
    writer._widths = [30] * len(fields)
    return writer


def _colored_row(fields: list[str]) -> str:
    writer = _color_writer(fields, use_color=True)
    buffer = io.StringIO()

    with contextlib.redirect_stdout(buffer):
        writer.write(_sample_record())
    return buffer.getvalue()


def test_table_title_cell_is_bold() -> None:
    out = _colored_row(['title'])
    assert '\x1b[1m' in out
    assert '\x1b[0m' in out


def test_table_company_cell_is_green() -> None:
    out = _colored_row(['company'])
    assert '\x1b[32m' in out


def test_table_place_cell_is_yellow() -> None:
    out = _colored_row(['place'])
    assert '\x1b[33m' in out


def test_table_date_cell_is_magenta() -> None:
    out = _colored_row(['date'])
    assert '\x1b[35m' in out


def test_table_link_cell_keeps_cyan() -> None:
    out = _colored_row(['link'])
    assert '\x1b[36m' in out


def test_table_insights_cell_is_coloured() -> None:
    # Previously uncoloured; every non-link field now carries a palette colour.
    out = _colored_row(['insights'])
    assert '\x1b[' in out


def test_table_job_index_cell_is_coloured() -> None:
    out = _colored_row(['job_index'])
    assert '\x1b[' in out


def test_table_every_non_link_field_is_coloured() -> None:
    for name in EventData._fields:
        if name in output_module.HYPERLINK_FIELDS:
            continue
        assert name in output_module.FIELD_COLORS
    for name in output_module.HYPERLINK_FIELDS:
        assert name not in output_module.FIELD_COLORS


def test_table_signature_field_colours() -> None:
    assert output_module.FIELD_COLORS['title'] == '\x1b[1m'
    assert output_module.FIELD_COLORS['company'] == '\x1b[32m'
    assert output_module.FIELD_COLORS['place'] == '\x1b[33m'
    assert output_module.FIELD_COLORS['date'] == '\x1b[35m'


def test_table_header_labels_are_bold() -> None:
    writer = _color_writer(['title', 'company'], use_color=True)
    buffer = io.StringIO()

    with contextlib.redirect_stdout(buffer):
        writer.write(_sample_record())
    header_line = buffer.getvalue().splitlines()[0]
    # Two data labels plus the prepended bold index header.
    assert header_line.count('\x1b[1m') == 3


def test_table_colour_preserves_alignment() -> None:
    fields = ['title', 'company', 'place', 'date', 'link']
    colored = _color_writer(fields, use_color=True)
    plain = _color_writer(fields, use_color=False)

    colored_buffer, plain_buffer = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(colored_buffer):
        colored.write(_sample_record())
    with contextlib.redirect_stdout(plain_buffer):
        plain.write(_sample_record())

    assert _strip_ansi(colored_buffer.getvalue()) == plain_buffer.getvalue()


def test_table_no_color_emits_no_escapes() -> None:
    fields = ['title', 'company', 'place', 'date', 'link']
    plain = _color_writer(fields, use_color=False)

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        plain.begin()
        plain.write(_sample_record())
    assert '\x1b[' not in buffer.getvalue()


# --- table sections (lazy header + blank-line separation) -----------------


def _record_at(location: str) -> EventData:
    return _sample_record()._replace(location=location)


def _plain_columnar_writer(fields: list[str]) -> TableWriter:
    writer = TableWriter(
        fields=fields,
        raw=False,
        vertical=False,
        use_color=False,
        use_hyperlinks=False,
        spinner=_disabled_spinner(),
    )
    writer._vertical = False
    writer._widths = [30] * len(fields)
    return writer


def _plain_vertical_writer(fields: list[str]) -> TableWriter:
    writer = TableWriter(
        fields=fields,
        raw=False,
        vertical=True,
        use_color=False,
        use_hyperlinks=False,
        spinner=_disabled_spinner(),
    )
    writer._vertical = True
    return writer


def test_begin_prints_nothing() -> None:
    writer = _plain_columnar_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.begin()
    assert buffer.getvalue() == ''


def test_columnar_header_printed_once_per_section() -> None:
    writer = _plain_columnar_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(_record_at('Remote'))
        writer.write(_record_at('Remote'))
    lines = buffer.getvalue().splitlines()

    # Header (labels) + rule, then two rows, and no blank line between them.
    assert lines[0].split() == ['index', 'title', 'company']
    assert set(lines[1].replace(' ', '')) == {'─'}
    assert '' not in lines
    # The header text appears exactly once.
    assert sum(1 for line in lines if line.split() == ['index', 'title', 'company']) == 1


def test_columnar_new_location_reprints_header_without_inter_section_blank() -> None:
    writer = _plain_columnar_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(_record_at('Remote'))
        writer.write(_record_at('Berlin'))
    lines = buffer.getvalue().splitlines()

    # header, rule, row, header, rule, row — the inter-section blank is owned by Feedback.
    assert '' not in lines
    assert lines[0].split() == ['index', 'title', 'company']
    assert lines[3].split() == ['index', 'title', 'company']
    assert set(lines[4].replace(' ', '')) == {'─'}


def test_columnar_prepends_continuous_index_column() -> None:
    writer = _plain_columnar_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(_record_at('Remote'))
        writer.write(_record_at('Remote'))
    lines = buffer.getvalue().splitlines()

    # Header leads with the index column; the two data rows carry a continuous,
    # right-justified ordinal.
    assert lines[0].split()[0] == 'index'
    width = output_module.INDEX_COLUMN_WIDTH
    assert lines[2].startswith('1'.rjust(width))
    assert lines[3].startswith('2'.rjust(width))


def test_columnar_index_resets_per_section() -> None:
    writer = _plain_columnar_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(_record_at('Remote'))
        writer.write(_record_at('Berlin'))
    lines = buffer.getvalue().splitlines()

    # header, rule, row for Remote, then header, rule, row for Berlin.
    first_row = '1'.rjust(INDEX_COLUMN_WIDTH)
    assert lines[2].startswith(first_row)
    # The new location restarts the index at 1 rather than continuing the count.
    assert lines[5].startswith(first_row)


def test_vertical_blank_between_jobs_same_section() -> None:
    writer = _plain_vertical_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(_record_at('Remote'))
        writer.write(_record_at('Remote'))
    lines = buffer.getvalue().splitlines()

    job_headers = [i for i, line in enumerate(lines) if line.startswith('── Job')]
    assert len(job_headers) == 2
    # No leading blank before the first job.
    assert lines[0].startswith('── Job 1')
    # Exactly one blank line immediately before the second job block.
    second = job_headers[1]
    assert lines[second - 1] == ''
    assert lines[second - 2] != ''
    # Continuous numbering across the section.
    assert lines[second].startswith('── Job 2')


def test_vertical_no_inter_section_blank() -> None:
    writer = _plain_vertical_writer(['title', 'company'])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(_record_at('Remote'))
        writer.write(_record_at('Berlin'))
    lines = buffer.getvalue().splitlines()

    job_headers = [i for i, line in enumerate(lines) if line.startswith('── Job')]
    assert len(job_headers) == 2
    second = job_headers[1]
    # No inter-section blank from the writer; the margin is owned by Feedback.
    assert lines[second - 1] != ''
    assert '' not in lines


# --- hiring team and the other optional signals ---------------------------

_EXISTING_FIELD_COLORS = {
    'query': '\x1b[34m',
    'location': '\x1b[31m',
    'resolved_location': '\x1b[92m',
    'job_id': '\x1b[93m',
    'job_index': '\x1b[94m',
    'title': '\x1b[1m',
    'company': '\x1b[32m',
    'company_employee_count': '\x1b[95m',
    'place': '\x1b[33m',
    'description': '\x1b[91m',
    'description_html': '\x1b[34m',
    'date': '\x1b[35m',
    'date_text': '\x1b[31m',
    'insights': '\x1b[92m',
    'salary': '\x1b[93m',
    'is_easy_apply': '\x1b[94m',
    'applicant_count': '\x1b[95m',
    'benefits': '\x1b[91m',
    'reposted': '\x1b[34m',
}

_ADA = HiringTeamMember(
    name='Ada Example',
    headline='Founding AI Engineer | Ex-Roblox | Ex-Yahoo',
    profile_link='https://example.com/in/ada-example',
    connection_degree='2nd',
    role='Job poster',
)
_ZOE = HiringTeamMember(name='Zoé Sample')


def _team_record(*members: HiringTeamMember) -> EventData:
    return _sample_record()._replace(hiring_team=list(members))


def _write_file(path: Path, record: EventData, raw: bool = False) -> str:
    writer = create_writer(_config(out_path=str(path), raw=raw), _disabled_spinner())
    writer.begin()
    writer.write(record)
    writer.end()
    return path.read_bytes().decode('utf-8')


def _csv_row(path: Path, record: EventData, raw: bool = False) -> dict[str, str]:
    text = _write_file(path, record, raw)
    return next(csv.DictReader(io.StringIO(text, newline='')))


def _table_lines(
    record: EventData,
    fields: list[str],
    *,
    vertical: bool = False,
    raw: bool = False,
    use_color: bool = False,
    use_hyperlinks: bool = False,
) -> list[str]:
    writer = TableWriter(fields, raw, vertical, use_color, use_hyperlinks, _disabled_spinner())
    writer._widths = [60] * len(fields)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        writer.write(record)
    # Not splitlines(), which would also split at the control characters under test.
    return buffer.getvalue().rstrip('\n').split('\n')


def test_new_fields_follow_the_existing_ones_with_their_defaults() -> None:
    assert EventData._fields[:23] == (
        'query',
        'location',
        'resolved_location',
        'job_id',
        'job_index',
        'link',
        'apply_link',
        'title',
        'company',
        'company_link',
        'company_employee_count',
        'company_img_link',
        'place',
        'description',
        'description_html',
        'date',
        'date_text',
        'insights',
        'salary',
        'is_easy_apply',
        'applicant_count',
        'benefits',
        'reposted',
    )
    assert list(EventData()._asdict().items())[23:] == [
        ('is_verified', False),
        ('is_promoted', False),
        ('is_actively_reviewing', None),
        ('is_early_applicant', None),
        ('company_industry', ''),
        ('company_followers', ''),
        ('company_linkedin_members', ''),
        ('company_description', ''),
        ('job_post_benefits', []),
        ('hiring_team', []),
    ]
    assert HiringTeamMember()._asdict() == {
        'name': '',
        'headline': '',
        'profile_link': '',
        'connection_degree': '',
        'role': '',
    }


def test_table_default_columns_and_existing_colours_are_stable() -> None:
    assert TABLE_DEFAULT_FIELDS == (
        'title',
        'company',
        'place',
        'date',
        'salary',
        'applicant_count',
        'benefits',
        'reposted',
        'link',
    )
    assert {
        name: output_module.FIELD_COLORS[name] for name in _EXISTING_FIELD_COLORS
    } == _EXISTING_FIELD_COLORS


@pytest.mark.parametrize('suffix', ['json', 'jsonl'])
@pytest.mark.parametrize('raw', [False, True])
def test_json_hiring_team_is_a_list_of_objects(tmp_path: Path, suffix: str, raw: bool) -> None:
    member = _ADA._replace(headline='Builds\n\tthings')
    text = _write_file(tmp_path / f'out.{suffix}', _team_record(member, _ZOE), raw)
    parsed = json.loads(text)
    record = parsed[0] if suffix == 'json' else parsed

    assert record['hiring_team'] == [
        {**member._asdict(), 'headline': 'Builds\n\tthings' if raw else 'Builds things'},
        _ZOE._asdict(),
    ]
    assert 'Zoé' in text


@pytest.mark.parametrize('suffix', ['json', 'jsonl'])
def test_json_empty_team_and_unknown_signals(tmp_path: Path, suffix: str) -> None:
    parsed = json.loads(_write_file(tmp_path / f'out.{suffix}', _team_record()))
    record = parsed[0] if suffix == 'json' else parsed

    assert record['hiring_team'] == []
    assert record['is_actively_reviewing'] is None
    assert record['is_early_applicant'] is None


def test_csv_hiring_team_round_trips_as_compact_json(tmp_path: Path) -> None:
    record = _team_record(_ADA, _ZOE)._replace(job_post_benefits=['Medical', '401(k)'])
    row = _csv_row(tmp_path / 'out.csv', record)

    assert json.loads(row['hiring_team']) == [_ADA._asdict(), _ZOE._asdict()]
    assert row['hiring_team'].startswith('[{"name":"Ada Example","headline":')
    assert 'Zoé' in row['hiring_team']
    assert row['job_post_benefits'] == 'Medical|401(k)'


def test_csv_hiring_team_collapses_whitespace_unless_raw(tmp_path: Path) -> None:
    record = _team_record(_ADA._replace(headline='Builds\nthings'))

    for raw, headline in ((False, 'Builds things'), (True, 'Builds\nthings')):
        row = _csv_row(tmp_path / 'out.csv', record, raw)
        assert json.loads(row['hiring_team'])[0]['headline'] == headline


def test_csv_empty_team_and_unknown_signals(tmp_path: Path) -> None:
    row = _csv_row(tmp_path / 'out.csv', _team_record())

    assert row['hiring_team'] == '[]'
    assert row['job_post_benefits'] == ''
    assert row['is_actively_reviewing'] == ''
    assert row['is_early_applicant'] == ''


def test_structured_output_keeps_control_characters_of_the_source(tmp_path: Path) -> None:
    member = _ADA._replace(name='Ada\x1b[31m Example')
    record = _team_record(member)

    assert json.loads(_write_file(tmp_path / 'out.jsonl', record))['hiring_team'] == [
        member._asdict()
    ]
    row = _csv_row(tmp_path / 'out.csv', record)
    assert json.loads(row['hiring_team']) == [member._asdict()]


def test_columnar_hiring_team_shows_names_and_roles() -> None:
    lines = _table_lines(_team_record(_ADA, _ZOE), ['hiring_team'])
    assert lines[-1].split(maxsplit=1)[1].rstrip() == 'Ada Example (Job poster), Zoé Sample'


def test_vertical_hiring_team_shows_every_known_detail() -> None:
    lines = _table_lines(_team_record(_ADA, _ZOE), ['hiring_team'], vertical=True)
    assert lines[1:] == [
        'hiring_team: Ada Example (Job poster) · Founding AI Engineer | Ex-Roblox | Ex-Yahoo'
        ' · 2nd · https://example.com/in/ada-example',
        '             Zoé Sample',
    ]


def test_vertical_hiring_team_links_the_profile() -> None:
    line = _table_lines(
        _team_record(_ADA), ['hiring_team'], vertical=True, use_color=True, use_hyperlinks=True
    )[1]
    url = _ADA.profile_link
    assert line.endswith(f' · \x1b]8;;{url}\x1b\\\x1b[36m{url}\x1b[0m\x1b]8;;\x1b\\')
    color = output_module.FIELD_COLORS['hiring_team']
    assert f'{color}Ada Example (Job poster)\x1b[0m' in line


@pytest.mark.parametrize('vertical', [False, True])
def test_table_empty_team_and_unknown_signals_are_blank(vertical: bool) -> None:
    fields = ['is_actively_reviewing', 'is_early_applicant', 'hiring_team']
    lines = _table_lines(_team_record(), fields, vertical=vertical)

    if vertical:
        assert [line.split(':')[1].strip() for line in lines[1:]] == ['', '', '']
    else:
        assert lines[-1].split() == ['1']


@pytest.mark.parametrize('vertical', [False, True])
@pytest.mark.parametrize('raw', [False, True])
def test_table_strips_control_characters_of_members(vertical: bool, raw: bool) -> None:
    member = HiringTeamMember(
        name='Ada\x1b[31m Exa\x9bmple',
        headline='Buil\x07der',
        profile_link='https://example.com/in/ada\x1b\\\x9c\x07-example',
        connection_degree='2\x00nd',
        role='Job\x1b]0;owned\x07 poster',
    )
    lines = _table_lines(_team_record(member), ['hiring_team'], vertical=vertical, raw=raw)
    out = '\n'.join(lines[1:])

    assert 'Ada[31m Example (Job]0;owned poster)' in out
    assert not re.search(r'[\x00-\x09\x0b-\x1f\x7f-\x9f]', out)
    if vertical:
        assert ' · Builder · 2nd · https://example.com/in/ada\\-example' in out


def test_vertical_link_target_is_stripped_before_the_escape_codes() -> None:
    member = HiringTeamMember(profile_link='https://example.com/in/ada\x07\x9c\x1b-example')
    line = _table_lines(_team_record(member), ['hiring_team'], vertical=True, use_hyperlinks=True)[
        1
    ]
    url = 'https://example.com/in/ada-example'
    assert line == f'hiring_team: \x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\'


@pytest.mark.parametrize('vertical', [False, True])
def test_table_strips_control_characters_of_every_field_of_a_job(vertical: bool) -> None:
    record = _sample_record()._replace(
        title='Engi\x1b[2Jneer', insights=['Re\x07mote', 'Full\x9b-time']
    )
    out = '\n'.join(_table_lines(record, ['title', 'insights'], vertical=vertical))

    assert 'Engi[2Jneer' in out
    assert 'Remote, Full-time' in out
    assert not re.search(r'[\x00-\x09\x0b-\x1f\x7f-\x9f]', out)


def test_table_raw_keeps_the_words_of_a_job_apart() -> None:
    record = _team_record(_ADA._replace(headline='Builds\r\n\tthings\x07'))._replace(
        title='foo\nbar', description='One\x1b \r\n\x07\n\tTwo\tThree  four\x9c', insights=['a\tb']
    )
    fields = ['title', 'description', 'insights', 'hiring_team']

    columnar = _table_lines(record, fields, raw=True)
    assert len(columnar) == 3
    cells = re.split(r' {3,}', columnar[2].strip())
    assert cells[0].endswith('  foo bar')
    assert cells[1:3] == ['One Two Three  four', 'a b']

    vertical = _table_lines(record, fields, vertical=True, raw=True)
    assert vertical[1:7] == [
        'title      : foo',
        'bar',
        'description: One ',
        '',
        ' Two Three  four',
        'insights   : a b',
    ]
    assert ' · Builds things · ' in vertical[7]


# --- posts ----------------------------------------------------------------

_posts_config = partial(CliConfig, subcommand='posts')

_POST_DEFAULT_TABLE_FIELDS = [
    'author_name',
    'author_headline',
    'date_text',
    'text',
    'job_links',
    'link',
]


def _post() -> EventPostData:
    return EventPostData(
        query='engineer',
        link='https://example.com/feed/update/1',
        urn='urn:li:activity:1',
        author_name='Ada Example',
        author_headline='Head of Talent',
        date='2026-08-21',
        date_text='3h',
        text='We are hiring.\n\nSend me a message.',
        job_links=['https://example.com/jobs/view/1', 'https://example.com/jobs/view/2'],
        reactions_count=0,
    )


def _write_posts(config: CliConfig, *posts: EventPostData) -> None:
    writer = create_writer(config, _disabled_spinner())
    writer.begin()
    for post in posts:
        writer.write(post)
    writer.end()


def _posts_table(
    monkeypatch: pytest.MonkeyPatch,
    *posts: EventPostData,
    fields: list[str] | None = None,
    all_fields: bool = False,
    vertical: bool = False,
    raw: bool = False,
) -> list[str]:
    """The lines a table of the posts prints to a wide terminal, without colour."""
    _fake_terminal_size(monkeypatch, 300)
    config = _posts_config(
        out_format='table', fields=fields, all_fields=all_fields, vertical=vertical, raw=raw
    )
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        _write_posts(config, *posts)
    return buffer.getvalue().rstrip('\n').split('\n')


def test_posts_table_is_vertical_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _posts_table(monkeypatch, _post(), _post()._replace(author_name='Zoé Sample'))[:9] == [
        '── Post 1 ──',
        'author_name    : Ada Example',
        'author_headline: Head of Talent',
        'date_text      : 3h',
        'text           : We are hiring. Send me a message.',
        'job_links      : https://example.com/jobs/view/1, https://example.com/jobs/view/2',
        'link           : https://example.com/feed/update/1',
        '',
        '── Post 2 ──',
    ]


def test_posts_table_has_columns_for_the_fields_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _posts_table(monkeypatch, _post(), fields=['author_name', 'text'])

    assert lines[0].split() == ['index', 'author_name', 'text']
    assert lines[2].split(maxsplit=1)[1].startswith('Ada Example ')
    assert lines[2].endswith('We are hiring. Send me a message.'.ljust(145))


def test_posts_table_with_fields_is_vertical_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _posts_table(monkeypatch, _post(), fields=['author_name'], vertical=True)

    assert lines == ['── Post 1 ──', 'author_name: Ada Example']


def test_posts_table_all_fields_are_those_of_a_post(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _posts_table(monkeypatch, _post(), all_fields=True)

    assert lines[0] == '── Post 1 ──'
    assert [line.split(':')[0].strip() for line in lines[1:]] == list(EventPostData._fields)
    # Zero is a count, unknown is not
    assert lines[-3].split(': ')[1] == '0'
    assert lines[-2].split(': ')[1] == ''


def test_posts_table_has_a_section_per_query(monkeypatch: pytest.MonkeyPatch) -> None:
    posts = [_post()._replace(query=query) for query in ('engineer', 'engineer', 'designer')]
    lines = _posts_table(monkeypatch, *posts, fields=['query'])

    assert [line.split() for line in lines if '─' not in line] == [
        ['index', 'query'],
        ['1', 'engineer'],
        ['2', 'engineer'],
        ['index', 'query'],
        ['1', 'designer'],
    ]


def test_posts_table_raw_keeps_paragraphs_in_the_vertical_layout_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    post = _post()._replace(text='One\x1b[2J.\r\n\nTwo\x07.', external_links=['a\x9bb', 'c\x7fd'])

    vertical = _posts_table(monkeypatch, post, raw=True)
    assert vertical[4:7] == ['text           : One[2J.', '', 'Two.']

    fields = ['text', 'external_links']
    columnar = _posts_table(monkeypatch, post, raw=True, fields=fields)
    assert columnar[2].split() == ['1', 'One[2J.', 'Two.', 'ab,', 'cd']


def test_posts_table_raw_keeps_the_words_of_a_post_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    post = _post()._replace(
        text='We are\nhiring.\r\n\r\n\tSend\tme\x07 a message.', external_links=['a\nb', 'c\x9c\td']
    )
    fields = ['text', 'external_links']

    columnar = _posts_table(monkeypatch, post, raw=True, fields=fields)
    assert len(columnar) == 3
    assert 'We are hiring. Send me a message. ' in columnar[2]
    assert 'a b, c d' in columnar[2]

    vertical = _posts_table(monkeypatch, post, raw=True, vertical=True, fields=fields)
    assert vertical[1:] == [
        'text          : We are',
        'hiring.',
        '',
        ' Send me a message.',
        'external_links: a',
        'b, c d',
    ]


def test_posts_table_colours_the_fields_that_are_not_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(output_module, '_use_color', lambda _config: True)
    lines = _posts_table(monkeypatch, _post())

    assert '\x1b[1mAda Example\x1b[0m' in lines[1]
    assert '\x1b[32mHead of Talent\x1b[0m' in lines[2]
    assert '\x1b[35m3h\x1b[0m' in lines[3]
    assert '\x1b[36mhttps://example.com/feed/update/1\x1b[0m' in lines[6]


def test_posts_fields_are_checked_against_those_of_a_post() -> None:
    assert resolve_fields(_posts_config(), 'table') == _POST_DEFAULT_TABLE_FIELDS
    assert resolve_fields(_posts_config(), 'jsonl') == list(EventPostData._fields)
    assert resolve_fields(_posts_config(fields=['posted_at']), 'csv') == ['posted_at']
    with pytest.raises(OutputConfigError, match="unknown field 'title'"):
        resolve_fields(_posts_config(fields=['title']), 'csv')
    with pytest.raises(OutputConfigError, match="unknown field 'posted_at'"):
        resolve_fields(_config(fields=['posted_at']), 'csv')


@pytest.mark.parametrize('suffix', ['json', 'jsonl'])
def test_posts_json_holds_every_field_with_its_characters(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f'out.{suffix}'
    post = _post()._replace(text='We are\x1b[31m hiring.\n\nSend\x07 me a message.')
    _write_posts(_posts_config(out_path=str(path), raw=True), post)

    data = json.loads(path.read_text(encoding='utf-8'))
    assert (data if suffix == 'jsonl' else data[0]) == post._asdict()


def test_posts_csv_holds_every_field_with_its_characters(tmp_path: Path) -> None:
    path = tmp_path / 'out.csv'
    post = _post()._replace(text='We are\x1b[31m hiring.\n\nSend\x07 me a message.')
    _write_posts(_posts_config(out_path=str(path), raw=True), post)

    with path.open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1
    assert list(rows[0]) == list(EventPostData._fields)
    assert rows[0]['text'] == post.text
    assert rows[0]['job_links'] == '|'.join(post.job_links)
    assert (rows[0]['reactions_count'], rows[0]['comments_count']) == ('0', '')
