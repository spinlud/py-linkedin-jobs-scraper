"""Offline tests for the login subcommand's error handling (linkedin_jobs_scraper.cli.main).

sign_in is replaced with a stub: no network, no browser, no credentials.
"""

from __future__ import annotations

import importlib
from typing import Protocol

import pytest

from linkedin_jobs_scraper.exceptions import ChromeNotFoundError, ProxyAuthenticationError
from linkedin_jobs_scraper.utils.browser import Error

# The cli package re-exports the main() function under the submodule's name, so the module
# itself is loaded by path to patch the sign_in it looks up.
main_module = importlib.import_module('linkedin_jobs_scraper.cli.main')

PROFILE = '/home/user/.linkedin-jobs-scraper'
PROXY = 'http://user:secret-pass@proxy.example:8080'
LAUNCH_MESSAGE = "Chromium distribution 'chrome' is not found at /opt/google/chrome/chrome"


class SignIn(Protocol):
    def __call__(self, _profile: object, **_options: object) -> None: ...


def _raise(error: Exception) -> SignIn:
    def _sign_in(_profile: object, **_options: object) -> None:
        raise error

    return _sign_in


def test_login_reports_a_browser_that_cannot_start_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = Error(f'{LAUNCH_MESSAGE}\nRun "patchright install chrome"')
    monkeypatch.setattr(main_module, 'sign_in', _raise(error))

    exit_code = main_module.main(['login', '--chrome-user-data-dir', PROFILE, '--no-color'])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert f'error: {LAUNCH_MESSAGE}\n' in captured.err
    assert 'patchright install' not in captured.err
    assert 'Traceback' not in captured.err
    assert 'Traceback' not in captured.out


def test_login_lets_other_exceptions_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, 'sign_in', _raise(RuntimeError('boom')))

    with pytest.raises(RuntimeError, match='boom'):
        main_module.main(['login', '--chrome-user-data-dir', PROFILE, '--no-color'])


def test_login_reports_a_proxy_refusing_its_credentials_without_the_password(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = ProxyAuthenticationError('The proxy refused its credentials (HTTP 407)')
    monkeypatch.setattr(main_module, 'sign_in', _raise(error))

    exit_code = main_module.main(
        ['login', '--chrome-user-data-dir', PROFILE, '--no-color', '--proxy', PROXY]
    )
    captured = capsys.readouterr()

    assert exit_code == 1
    assert 'error: The proxy refused its credentials (HTTP 407)\n' in captured.err
    assert 'Traceback' not in captured.err
    assert 'secret-pass' not in captured.out + captured.err


def test_login_reports_missing_chrome_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = ChromeNotFoundError('Google Chrome was not found at /nope/chrome.')
    monkeypatch.setattr(main_module, 'sign_in', _raise(error))

    exit_code = main_module.main(['login', '--chrome-user-data-dir', PROFILE, '--no-color'])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert 'error: Google Chrome was not found at /nope/chrome.' in captured.err
    assert 'Traceback' not in captured.err
