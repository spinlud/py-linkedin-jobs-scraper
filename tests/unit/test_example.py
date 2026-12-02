"""The shipped example starts, and asks for searches LinkedinScraper accepts."""

from __future__ import annotations

import importlib
import runpy
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.strategies import AuthenticatedStrategy
from linkedin_jobs_scraper.utils.location_picker import PickedLocation
from tests.unit.test_job_events import FakePage, fake_browser

scraper_module = importlib.import_module('linkedin_jobs_scraper.linkedin_scraper')

EXAMPLE = Path(__file__).parents[2] / 'examples' / 'example1.py'


def test_the_example_runs_its_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    searches: list[str] = []
    monkeypatch.setattr(Config, 'LI_AT_COOKIE', 'session-value')
    monkeypatch.setattr(scraper_module, 'open_browser', fake_browser(FakePage()))

    async def resolve_location(*_args: object) -> PickedLocation:
        return PickedLocation(geo_id='103644278', label='United States')

    async def run(_self: object, _page: object, search_url: str, *_args: object) -> None:
        searches.append(search_url)

    monkeypatch.setattr(AuthenticatedStrategy, 'resolve_location', resolve_location)
    monkeypatch.setattr(AuthenticatedStrategy, 'run', run)

    runpy.run_path(str(EXAMPLE))

    params = [parse_qs(urlparse(search).query) for search in searches]
    assert [search.get('geoId') for search in params] == [None, ['103644278']]
    assert all(search['keywords'] for search in params)
