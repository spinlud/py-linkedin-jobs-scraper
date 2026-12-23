"""`ensure_session` on Chrome with a real profile: a window to sign in opens only for a profile
LinkedIn has loaded without a session, never for one whose check LinkedIn did not answer."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from linkedin_jobs_scraper import login
from linkedin_jobs_scraper.utils.browser import BrowserOptions, navigate, open_browser
from linkedin_jobs_scraper.utils.constants import HOME_URL
from linkedin_jobs_scraper.utils.session import (
    REMEMBER_COOKIE_MAX_AGE,
    SESSION_COOKIE_DOMAIN,
    SESSION_COOKIE_NAME,
    set_cookie,
)

from .fake_linkedin import SESSION, THROTTLED_PATH

LINKEDIN = HOME_URL.rstrip('/')


def _make_profile(profile: Path, session: str | None) -> None:
    async def run() -> list[str]:
        async with open_browser(chrome_user_data_dir=str(profile)) as page:
            await navigate(page, HOME_URL)
            if session is not None:
                assert await set_cookie(
                    page,
                    SESSION_COOKIE_NAME,
                    session,
                    SESSION_COOKIE_DOMAIN,
                    REMEMBER_COOKIE_MAX_AGE,
                )
        # Relaunched, the profile holds what a profile a person signed in with would
        async with open_browser(chrome_user_data_dir=str(profile)) as page:
            return [cookie['name'] for cookie in await page.context.cookies()]

    names = asyncio.run(run())
    assert (SESSION_COOKIE_NAME in names) is (session is not None)


@pytest.fixture
def signed_in_profile(tmp_path: Path) -> Path:
    profile = tmp_path / 'signed-in'
    _make_profile(profile, SESSION)
    return profile


@pytest.fixture
def signed_out_profile(tmp_path: Path) -> Path:
    profile = tmp_path / 'signed-out'
    _make_profile(profile, None)
    return profile


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    opened: list[Path] = []

    async def sign_in(profile: Path, _options: BrowserOptions) -> bool:
        opened.append(profile)
        return True

    monkeypatch.setattr(login, '_sign_in', sign_in)
    return opened


def test_a_signed_in_profile_opens_no_window(signed_in_profile: Path, windows: list[Path]) -> None:
    assert asyncio.run(login.ensure_session(signed_in_profile)) is True
    assert windows == []


def test_a_signed_out_profile_opens_a_window(signed_out_profile: Path, windows: list[Path]) -> None:
    assert asyncio.run(login.ensure_session(signed_out_profile)) is True
    assert windows == [signed_out_profile]


@pytest.mark.parametrize(
    'home', [f'{LINKEDIN}{THROTTLED_PATH}', 'https://unreachable.test/'], ids=['429', 'unreachable']
)
def test_a_signed_in_profile_whose_check_linkedin_did_not_answer_opens_no_window(
    monkeypatch: pytest.MonkeyPatch, signed_in_profile: Path, windows: list[Path], home: str
) -> None:
    monkeypatch.setattr(login, 'HOME_URL', home)

    with pytest.raises(RuntimeError, match='Could not check whether the profile is signed in'):
        asyncio.run(login.ensure_session(signed_in_profile))

    assert windows == []
