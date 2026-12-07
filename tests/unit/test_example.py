"""The shipped example and the README's example start, and ask for searches LinkedinScraper accepts."""

from __future__ import annotations

import importlib
import logging
import runpy
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.events import Events
from linkedin_jobs_scraper.linkedin_scraper import LinkedinScraper
from linkedin_jobs_scraper.query import Query
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy
from linkedin_jobs_scraper.utils.location_picker import PickedLocation
from tests.unit.test_job_events import FakePage, fake_browser

scraper_module = importlib.import_module('linkedin_jobs_scraper.linkedin_scraper')

EXAMPLE = Path(__file__).parents[2] / 'examples' / 'example1.py'
README = Path(__file__).parents[2] / 'README.md'


def stub_scraping(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the browser and the strategy's page work, returning the searches the run asks for."""
    searches: list[str] = []
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(FakePage()))

    async def resolve_location(*_args: object) -> PickedLocation:
        return PickedLocation(geo_id='103644278', label='United States')

    async def run(_self: object, _page: object, search_url: str, *_args: object) -> None:
        searches.append(search_url)

    monkeypatch.setattr(AuthenticatedStrategy, 'resolve_location', resolve_location)
    monkeypatch.setattr(AuthenticatedStrategy, 'run', run)
    return searches


def readme_programmatic_example() -> str:
    """The first python block under the README's Programmatic heading."""
    section = README.read_text(encoding='utf-8').split('\n### Programmatic\n', 1)[1]
    return section.split('```python\n', 1)[1].split('\n```', 1)[0]


def test_the_example_runs_its_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    searches = stub_scraping(monkeypatch)

    runpy.run_path(str(EXAMPLE))

    params = [parse_qs(urlparse(search).query) for search in searches]
    assert [search.get('geoId') for search in params] == [None, ['103644278']]
    assert all(search['keywords'] for search in params)


def test_the_readme_example_runs_its_searches_and_listens_to_its_callbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searches = stub_scraping(monkeypatch)
    # The example configures the root logger, which belongs to the test run
    monkeypatch.setattr(logging, 'basicConfig', lambda **_kwargs: None)
    namespace: dict[str, object] = {}

    exec(compile(readme_programmatic_example(), str(README), 'exec'), namespace)

    queries = namespace['queries']
    assert isinstance(queries, list)
    assert queries
    for query in queries:
        assert isinstance(query, Query)
        query.validate()
        assert query.query.strip()
    assert searches

    scraper = namespace['scraper']
    assert isinstance(scraper, LinkedinScraper)
    registered = {
        event: [listener['cb'] for listener in scraper._emitter[event]] for event in Events
    }
    callbacks = [value for name, value in namespace.items() if name.startswith('on_')]
    assert callbacks
    for callback in callbacks:
        assert any(callback in cbs for cbs in registered.values()), callback
    for event in (Events.BEGIN, Events.DATA, Events.METRICS, Events.ERROR, Events.END):
        assert registered[event], event
