"""A local HTTP proxy that asks for a password and tunnels every request to the fake LinkedIn."""

from __future__ import annotations

import base64
import select
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The name the browser is given for the proxy; the network block resolves it to this machine
PROXY_HOST = 'proxy.test'


class FakeProxy:
    def __init__(self, target_port: int, username: str, password: str) -> None:
        fake = self
        expected = 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()
        # The host:port of each tunnel opened, and of each one refused for its credentials
        self.tunnels: list[str] = []
        self.refused: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            timeout = 5

            def do_CONNECT(self) -> None:
                if self.headers.get('Proxy-Authorization') != expected:
                    fake.refused.append(self.path)
                    self.send_response(407)
                    self.send_header('Proxy-Authenticate', 'Basic realm="fake"')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                fake.tunnels.append(self.path)
                # Whatever host was asked for, the tunnel ends at the fake LinkedIn
                with socket.create_connection(('127.0.0.1', target_port)) as upstream:
                    self.send_response(200, 'Connection established')
                    self.end_headers()
                    _relay(self.connection, upstream)
                self.close_connection = True

            def log_message(self, *_args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port: int = self._server.server_address[1]

    def url(self, username: str, password: str) -> str:
        return f'http://{username}:{password}@{PROXY_HOST}:{self.port}'

    @contextmanager
    def serving(self) -> Iterator[FakeProxy]:
        thread = threading.Thread(target=self._server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield self
        finally:
            self._server.shutdown()
            thread.join()
            self._server.server_close()


def _relay(client: socket.socket, upstream: socket.socket) -> None:
    sockets = [client, upstream]
    while True:
        readable, _, failed = select.select(sockets, [], sockets, 5)
        if failed or not readable:
            return
        for source in readable:
            try:
                data = source.recv(65536)
            except OSError:
                return
            if not data:
                return
            (upstream if source is client else client).sendall(data)
