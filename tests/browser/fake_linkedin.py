"""A local TLS server answering as www.linkedin.com, for an account signed in with SESSION."""

from __future__ import annotations

import json
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import sleep
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from . import pages

SESSION = 'fake-session'

# A navigation refused with an empty body, as LinkedIn throttles a fast run
THROTTLED_PATH = '/throttled/'
# A page whose response starts only after SLOW_DELAY seconds
SLOW_PATH = '/slow/'
SLOW_DELAY = 3
# A page answering with li_at expired, as LinkedIn retires a session
SIGN_OUT_PATH = '/signed-out/'
EXPIRED_SESSION = (
    'li_at=deleted; Domain=.www.linkedin.com; Path=/; Secure; HttpOnly; '
    'Expires=Thu, 01 Jan 1970 00:00:00 GMT'
)
# LinkedIn's sign in page, whoever asks for it
SIGN_IN_PATH = '/login/'
# A page showing nothing but its path, on a sign in path and on another one
BARE_SIGN_IN_PATH = '/checkpoint/lg/login'
BARE_PATH = '/bare/'


class Request(NamedTuple):
    path: str
    headers: dict[str, str]


class FakeLinkedin:
    def __init__(self, certificate: Path) -> None:
        fake = self
        self.requests: list[Request] = []
        # Ids of the jobs whose details are refused the first time they are asked for
        self.throttled_once: set[str] = set()
        # Override for the parts of a search results page, when a test swaps the whole page
        self.search: tuple[str, ...] | None = None
        # The parts of a page of posts
        self.posts: tuple[str, ...] = pages.posts(*pages.POST_CARDS)
        # The cards each scroll of a page of posts brings, batch after batch
        self.post_batches: list[tuple[str, ...]] = []
        # How many times each batch of posts is refused before it is served
        self.post_refusals: dict[int, int] = {}
        # Batches of posts answered, the first time they are asked for, by retiring the session
        self.post_sign_outs: set[int] = set()
        # Seconds a batch of posts takes to answer
        self.posts_delay: float = 0
        # Whether every job's details come back in a shape the scraper cannot read
        self.details_changed = False
        # The people one can reach out to, on the details of every job
        self.people_slot = pages.NO_PEOPLE
        # How many clicks on the location control of each search page open nothing
        self.picker_ignored_clicks = 0
        # How many search pages, from the first, ignore every click on their location control
        self.picker_fail_loads = 0
        # Seconds the location suggestions take to answer
        self.picker_delay: float = 0
        # Whether the first request for location suggestions is refused
        self.picker_throttled_once = False
        # Whether the first Backspace in the picker's textbox deletes only its last character
        self.picker_corrupt_clear_once = False
        self._search_loads = 0
        # The language of the signed in account, which its pages are rendered in
        self.lang = 'en'

        class Handler(BaseHTTPRequestHandler):
            # Ends the connections Chrome opens ahead of need and never uses
            timeout = 5

            def do_GET(self) -> None:
                fake._answer(self)

            def do_POST(self) -> None:
                fake._answer_action(self)

            def log_message(self, *_args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port: int = self._server.server_address[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate)
        # Each connection is negotiated in its own thread, so an idle one holds up no other
        self._server.socket = context.wrap_socket(
            self._server.socket, server_side=True, do_handshake_on_connect=False
        )

    @property
    def requested(self) -> list[str]:
        return [request.path for request in self.requests]

    @contextmanager
    def serving(self) -> Iterator[FakeLinkedin]:
        thread = threading.Thread(target=self._server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield self
        finally:
            self._server.shutdown()
            thread.join()
            self._server.server_close()

    def _answer(self, handler: BaseHTTPRequestHandler) -> None:
        self.requests.append(Request(handler.path, dict(handler.headers.items())))
        status, parts = self._page(handler.path, handler.headers.get('Cookie', ''))
        path = urlsplit(handler.path).path

        try:
            if path == SLOW_PATH:
                sleep(SLOW_DELAY)
            if path == pages.LOCATIONS_PATH:
                sleep(self.picker_delay)
            handler.send_response(status)
            if path == SIGN_OUT_PATH:
                handler.send_header('Set-Cookie', EXPIRED_SESSION)
            handler.send_header('Content-Type', 'text/html; charset=utf-8')
            handler.end_headers()
            for index, part in enumerate(parts):
                if index:
                    sleep(0.7)
                handler.wfile.write(part.replace(pages.HEAD, pages.head(self.lang)).encode())
        except OSError:
            # The browser left the page before the end of it
            pass

    def _answer_action(self, handler: BaseHTTPRequestHandler) -> None:
        """The answer to the navigation request of a server-action apply button, or to the
        request a page of posts makes for more of them"""
        self.requests.append(Request(handler.path, dict(handler.headers.items())))
        length = int(handler.headers.get('Content-Length', '0'))
        body: object = json.loads(handler.rfile.read(length) or b'null')
        job_id = body.get('jobId') if isinstance(body, dict) else None
        session = SimpleCookie(handler.headers.get('Cookie', '')).get('li_at')
        signs_out = False

        if urlsplit(handler.path).path == pages.PAGINATION_PATH:
            batch = body.get('batch') if isinstance(body, dict) else None
            assert isinstance(batch, int)
            signs_out = batch in self.post_sign_outs
            self.post_sign_outs.discard(batch)
            is_signed_in = session is not None and session.value == SESSION and not signs_out
            status, answer = self._more_posts(batch) if is_signed_in else (401, b'')
            sleep(self.posts_delay)
        elif (
            urlsplit(handler.path).path != pages.NAVIGATION_PATH
            or session is None
            or session.value != SESSION
            or job_id not in pages.SERVER_ACTION_JOBS
        ):
            status, answer = 404, b''
        else:
            status, answer = 200, pages.navigation_answer(job_id).encode()

        try:
            handler.send_response(status)
            if signs_out:
                handler.send_header('Set-Cookie', EXPIRED_SESSION)
            handler.send_header('Content-Type', 'application/octet-stream')
            handler.send_header('Content-Length', str(len(answer)))
            handler.end_headers()
            handler.wfile.write(answer)
        except OSError:
            # The browser left the page before the end of it
            pass

    def _more_posts(self, batch: int) -> tuple[int, bytes]:
        if self.post_refusals.get(batch, 0):
            self.post_refusals[batch] -= 1
            return 429, b''
        # Nothing comes after the last batch
        cards = self.post_batches[batch - 1] if batch <= len(self.post_batches) else ()
        return 200, ''.join(cards).encode()

    def _search(self, geo_id: str | None) -> tuple[str, ...]:
        self._search_loads += 1
        ignored_clicks = self.picker_ignored_clicks
        if self._search_loads <= self.picker_fail_loads:
            ignored_clicks = 1000
        corrupt_clear = self.picker_corrupt_clear_once
        self.picker_corrupt_clear_once = False
        return pages.search(geo_id, ignored_clicks, corrupt_clear)

    def _search_page(self, query: dict[str, list[str]]) -> tuple[str, ...]:
        if query.get('start') == ['0'] and query.get('keywords') == [pages.SERVER_ACTION_QUERY]:
            return pages.SERVER_ACTION_SEARCH
        if self.search is not None:
            return self.search
        return self._search(query.get('geoId', [None])[0])

    def _job_details(self, job_id: str) -> tuple[int, tuple[str, ...]]:
        if job_id in self.throttled_once:
            self.throttled_once.remove(job_id)
            return 429, ()
        if self.details_changed:
            return 200, (pages.CHANGED_DETAILS,)
        return 200, (pages.job_details(job_id, people_slot=self.people_slot),)

    def _page(self, url: str, cookie: str) -> tuple[int, tuple[str, ...]]:
        """The status and the parts of the page, which is streamed in one part after the other"""
        path = urlsplit(url).path
        query = parse_qs(urlsplit(url).query)

        session = SimpleCookie(cookie).get('li_at')
        is_signed_in = session is not None and session.value == SESSION

        if path in ('/', SLOW_PATH):
            return 200, (pages.HOME if is_signed_in else pages.GUEST_HOME,)

        if path == SIGN_IN_PATH:
            return 200, (pages.SIGN_IN,)

        if path in (BARE_SIGN_IN_PATH, BARE_PATH):
            return 200, (pages.HEAD,)

        if path == THROTTLED_PATH:
            return 429, ()

        if path == SIGN_OUT_PATH or not is_signed_in:
            return 200, (pages.SIGNED_OUT,)

        if path == '/jobs/search-results/':
            return 200, self._search_page(query)

        if path == '/search/results/content/':
            return 200, self.posts

        if path == pages.LOCATIONS_PATH:
            if self.picker_throttled_once:
                self.picker_throttled_once = False
                return 429, ()
            return 200, (pages.autocomplete(query.get('q', [''])[0]),)

        job_id = ''.join(filter(str.isdigit, path))

        if path == f'/jobs/view/{job_id}/':
            return 200, (pages.single_job(job_id, self.people_slot),)

        if path == f'{pages.DETAILS_PATH}{job_id}' and job_id in pages.JOBS:
            return self._job_details(job_id)

        return 404, ()
