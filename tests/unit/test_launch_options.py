"""What Chrome is launched with: the defaults, chrome_path, chrome_args and the proxy."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from linkedin_jobs_scraper.exceptions import ChromeNotFoundError
from linkedin_jobs_scraper.utils import browser
from linkedin_jobs_scraper.utils.browser import (
    PATCHRIGHT_DISABLE_FEATURES,
    BrowserOptions,
    launch_options,
    parse_proxy,
)

USER_AGENT = 'Mozilla/5.0 (Macintosh) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0'


def test_headless_options_are_exact() -> None:
    options = launch_options(BrowserOptions(), headless=True, user_agent=USER_AGENT, sandbox=True)

    assert options == {
        'channel': 'chrome',
        'headless': True,
        'no_viewport': True,
        'accept_downloads': False,
        'chromium_sandbox': True,
        'ignore_default_args': [PATCHRIGHT_DISABLE_FEATURES],
        'args': [
            '--lang=en-GB',
            '--window-size=1472,828',
            f'--user-agent={USER_AGENT}',
            '--screen-info={1920x1080}',
            options['args'][-1],
        ],
    }


def test_headed_options_report_the_real_screen() -> None:
    options = launch_options(BrowserOptions(), headless=False, user_agent=None, sandbox=True)

    assert options['headless'] is False
    assert not any(arg.startswith('--screen-info') for arg in options['args'])
    assert not any(arg.startswith('--user-agent') for arg in options['args'])


@pytest.mark.parametrize('headless', [True, False])
def test_storage_partitioning_is_left_on_by_a_feature_list_passed_last(headless: bool) -> None:
    args = launch_options(BrowserOptions(), headless, USER_AGENT, sandbox=True)['args']

    disable_features = args[-1]
    assert disable_features.startswith('--disable-features=')
    features = disable_features.removeprefix('--disable-features=').split(',')
    patchright_features = PATCHRIGHT_DISABLE_FEATURES.removeprefix('--disable-features=').split(',')
    assert 'ThirdPartyStoragePartitioning' in patchright_features
    assert features == [f for f in patchright_features if f != 'ThirdPartyStoragePartitioning']


@pytest.mark.parametrize('headless', [True, False])
def test_the_keychain_flags_patchright_passes_are_never_removed(headless: bool) -> None:
    ignored = launch_options(BrowserOptions(), headless, USER_AGENT, sandbox=True)[
        'ignore_default_args'
    ]

    assert not any('keychain' in arg or 'password-store' in arg for arg in ignored)


@pytest.mark.parametrize('sandbox', [True, False])
def test_the_sandbox_is_asked_for_unless_chrome_cannot_start_in_it(sandbox: bool) -> None:
    options = launch_options(BrowserOptions(), True, USER_AGENT, sandbox=sandbox)

    assert options['chromium_sandbox'] is sandbox


def test_the_sandbox_is_off_only_for_root_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setattr(sys, 'platform', 'linux')
    assert browser.can_sandbox() is False

    monkeypatch.setattr(os, 'geteuid', lambda: 1000, raising=False)
    assert browser.can_sandbox() is True

    monkeypatch.setattr(os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    assert browser.can_sandbox() is True


def test_chrome_path_replaces_the_installed_chrome(tmp_path: Path) -> None:
    chrome = tmp_path / 'chrome'
    chrome.touch()
    options = launch_options(
        BrowserOptions.create(chrome_path=str(chrome)), True, USER_AGENT, sandbox=True
    )

    assert options['executable_path'] == str(chrome)
    assert 'channel' not in options


def test_a_chrome_path_that_does_not_exist_is_refused_before_chrome_starts(
    tmp_path: Path,
) -> None:
    missing = tmp_path / 'nope' / 'chrome'

    with pytest.raises(ChromeNotFoundError) as raised:
        BrowserOptions.create(chrome_path=str(missing))

    assert str(raised.value) == (
        f'Google Chrome was not found at {missing}. '
        'Install Google Chrome, or pass chrome_path (--chrome-path)'
    )
    assert isinstance(raised.value, FileNotFoundError)


def test_a_missing_chrome_path_is_reported_with_its_home_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv('HOME', str(tmp_path))

    with pytest.raises(ChromeNotFoundError, match=f'at {tmp_path}/chrome\\.'):
        BrowserOptions.create(chrome_path='~/chrome')


def test_chrome_args_come_after_the_defaults_which_stay() -> None:
    defaults = launch_options(BrowserOptions(), True, USER_AGENT, sandbox=True)['args']
    options = launch_options(
        BrowserOptions.create(chrome_args=['--window-size=1000,700', '--no-sandbox']),
        True,
        USER_AGENT,
        sandbox=True,
    )

    assert options['args'] == [*defaults, '--window-size=1000,700', '--no-sandbox']


@pytest.mark.parametrize(
    'arg, instead',
    [
        ('--user-data-dir=/tmp/profile', 'chrome_user_data_dir'),
        ('--headless', 'headless'),
        ('--headless=new', 'headless'),
        ('--user-agent=Mozilla/5.0', 'masks'),
        ('--proxy-server=http://host:8080', 'proxy'),
        ('--lang=it', 'English'),
    ],
)
def test_five_flags_are_refused_naming_what_to_use_instead(arg: str, instead: str) -> None:
    with pytest.raises(ValueError, match=instead) as raised:
        BrowserOptions.create(chrome_args=[arg])

    assert arg.split('=', maxsplit=1)[0] in str(raised.value)


@pytest.mark.parametrize(
    'arg', ['-user-agent=Mozilla/5.0', '--User-Agent=Mozilla/5.0', '-headless', '--HEADLESS=new']
)
def test_a_refused_flag_is_refused_however_chrome_would_still_read_it(arg: str) -> None:
    with pytest.raises(ValueError, match='chrome_args'):
        BrowserOptions.create(chrome_args=[arg])


@pytest.mark.parametrize(
    'arg',
    [
        '--enable-automation',
        '--disable-blink-features=Foo',
        '--password-store=gnome-libsecret',
        '--remote-debugging-port=9222',
        '--remote-debugging-address=0.0.0.0',
        '--remote-debugging-pipe',
    ],
)
def test_a_flag_that_would_undo_the_masking_or_the_keychain_is_refused(arg: str) -> None:
    with pytest.raises(ValueError, match=arg.split('=', maxsplit=1)[0]):
        BrowserOptions.create(chrome_args=[arg])


def test_a_flag_that_only_starts_like_a_refused_one_is_kept() -> None:
    options = BrowserOptions.create(chrome_args=['--headless-mode-x', '--language-detection'])

    assert options.chrome_args == ('--headless-mode-x', '--language-detection')


def test_chrome_args_must_be_a_list_of_strings() -> None:
    with pytest.raises(ValueError, match='chrome_args'):
        BrowserOptions.create(chrome_args='--no-sandbox')
    with pytest.raises(ValueError, match='chrome_args'):
        BrowserOptions.create(chrome_args=[1])  # type: ignore[list-item]  # not a str


def test_the_proxy_is_passed_to_patchright() -> None:
    options = launch_options(
        BrowserOptions.create(proxy='http://user:pass@host:8080'), True, USER_AGENT, sandbox=True
    )

    assert options['proxy'] == {
        'server': 'http://host:8080',
        'username': 'user',
        'password': 'pass',
    }


def test_no_proxy_is_passed_without_one() -> None:
    assert 'proxy' not in launch_options(BrowserOptions(), True, USER_AGENT, sandbox=True)


@pytest.mark.parametrize(
    'url, expected',
    [
        (
            'http://user:pass@host:8080',
            {'server': 'http://host:8080', 'username': 'user', 'password': 'pass'},
        ),
        (
            'http://us%40er:p%3Ass%2Fw@host:8080',
            {'server': 'http://host:8080', 'username': 'us@er', 'password': 'p:ss/w'},
        ),
        ('http://host:8080', {'server': 'http://host:8080'}),
        ('https://proxy.example:443', {'server': 'https://proxy.example:443'}),
        ('socks5://127.0.0.1:1080', {'server': 'socks5://127.0.0.1:1080'}),
        ('http://[::1]:3128', {'server': 'http://[::1]:3128'}),
    ],
)
def test_a_proxy_url_is_parsed(url: str, expected: dict[str, str]) -> None:
    assert parse_proxy(url) == expected


def test_a_socks_proxy_with_credentials_is_refused() -> None:
    with pytest.raises(ValueError, match='SOCKS') as raised:
        parse_proxy('socks5://user:secret-pass@host:1080')

    assert 'secret-pass' not in str(raised.value)


@pytest.mark.parametrize(
    'url',
    [
        'user:secret-pass@host:8080',
        'host:8080',
        'http://user:secret-pass@host',
        'http://user:secret-pass@host:notaport',
        'http://user:secret-pass@:8080',
        'ftp://user:secret-pass@host:21',
        '',
    ],
)
def test_a_proxy_url_without_scheme_host_or_port_is_refused_without_echoing_it(url: str) -> None:
    with pytest.raises(ValueError, match='proxy') as raised:
        parse_proxy(url)

    assert 'secret-pass' not in str(raised.value)
    assert 'secret-pass' not in repr(raised.value)


def test_browser_options_never_show_the_proxy_password() -> None:
    options = BrowserOptions.create(proxy='http://user:secret-pass@host:8080')

    assert 'secret-pass' not in repr(options)
    assert 'secret-pass' not in str(options)
    assert options.proxy_server == 'http://host:8080'
