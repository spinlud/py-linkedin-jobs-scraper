"""A browser that refuses a cookie operation never gets its message, and so the cookie, logged."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

import pytest

from linkedin_jobs_scraper import login
from linkedin_jobs_scraper.config import Config
from linkedin_jobs_scraper.utils import session
from linkedin_jobs_scraper.utils.browser import Error

SECRET = 'secret-cookie-value'


class RefusingContext:
    """A cookie jar whose browser answers every call with an error that quotes the cookie."""

    async def cookies(self, _urls: str | Sequence[str] | None = None) -> list[dict[str, str]]:
        raise Error(f'cookies failed: {SECRET}')

    async def add_cookies(self, _cookies: Sequence[dict[str, object]]) -> None:
        raise Error(f'addCookies refused {SECRET}')


class RefusingPage:
    url = 'https://www.linkedin.com/feed/'
    context = RefusingContext()


@pytest.fixture
def warnings(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.WARNING, logger=Config.LOGGER_NAMESPACE)
    return caplog


def test_a_refused_cookie_is_reported_without_the_browser_message(
    warnings: pytest.LogCaptureFixture,
) -> None:
    page = RefusingPage()

    assert not asyncio.run(session.set_cookie(page, 'li_at', SECRET, '.www.linkedin.com'))  # type: ignore[arg-type]  # a stand-in for the browser page

    assert 'Failed to set the li_at cookie' in warnings.text
    assert SECRET not in warnings.text


def test_an_unreadable_optional_cookie_is_reported_without_the_browser_message(
    warnings: pytest.LogCaptureFixture,
) -> None:
    page = RefusingPage()

    assert asyncio.run(login._read_optional_cookie(page, 'li_rm')) is None  # type: ignore[arg-type]  # a stand-in for the browser page

    assert 'Failed to read the li_rm cookie' in warnings.text
    assert SECRET not in warnings.text
