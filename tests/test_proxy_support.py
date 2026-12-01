"""
Tests for bin/proxy_support.py (SOCKS5 URL parsing and the urllib opener).

 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import json
import socket
import struct
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "bin"))

import proxy_support as ps


def test_parse_socks5_decodes_credentials():
    proxy = ps.parse_socks_proxy("socks5://user:p%40ss@127.0.0.1:1080")
    assert proxy == ps.SocksProxy("127.0.0.1", 1080, "user", "p@ss", False)


def test_parse_socks5h_sets_rdns():
    proxy = ps.parse_socks_proxy("socks5h://proxy.example:9050")
    assert proxy.host == "proxy.example"
    assert proxy.port == 9050
    assert proxy.rdns is True


@pytest.mark.parametrize(
    "value",
    [
        "http://127.0.0.1:1080",
        "socks5://127.0.0.1",
        "socks5://:1080",
        "socks5://127.0.0.1:notaport",
    ],
)
def test_parse_rejects_bad_urls(value):
    with pytest.raises(ValueError):
        ps.parse_socks_proxy(value)


def test_telethon_proxy_shape():
    proxy = ps.SocksProxy("host", 1080, "u", "p", True)
    assert ps.telethon_proxy(proxy) == {
        "proxy_type": "socks5",
        "addr": "host",
        "port": 1080,
        "username": "u",
        "password": "p",
        "rdns": True,
    }


def test_telethon_accepts_proxy_dict():
    pytest.importorskip("python_socks")
    pytest.importorskip("telethon")
    from python_socks import ProxyType
    from telethon.network.connection.connection import Connection

    proxy = ps.SocksProxy("host", 1080, "u", "p", True)
    assert Connection._parse_proxy(**ps.telethon_proxy(proxy)) == (
        ProxyType.SOCKS5,
        "host",
        1080,
        "u",
        "p",
        True,
    )


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.1.2.3", True),
        ("::1", True),
        ("[::1]", True),
        ("localhost", True),
        ("example.com", False),
        ("10.0.0.1", False),
    ],
)
def test_is_loopback(host, expected):
    assert ps.is_loopback(host) is expected


class _Pong(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"pong"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _recv_exact(conn, size):
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise ConnectionError("short read")
        data += chunk
    return data


class _FakeSocks5:
    """Minimal SOCKS5 server (no auth, CONNECT) that records destinations."""

    def __init__(self):
        self.requests = []
        self._listener = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen()
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            _version, count = _recv_exact(conn, 2)
            _recv_exact(conn, count)
            conn.sendall(b"\x05\x00")
            _version, _cmd, _rsv, atyp = _recv_exact(conn, 4)
            if atyp == 1:
                host = socket.inet_ntoa(_recv_exact(conn, 4))
            elif atyp == 3:
                length = _recv_exact(conn, 1)[0]
                host = _recv_exact(conn, length).decode()
            else:
                host = socket.inet_ntop(socket.AF_INET6, _recv_exact(conn, 16))
            port = struct.unpack("!H", _recv_exact(conn, 2))[0]
            self.requests.append((host, port))
            upstream = socket.create_connection((host, port), timeout=5)
            conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            relay = threading.Thread(
                target=self._pipe, args=(upstream, conn), daemon=True
            )
            relay.start()
            self._pipe(conn, upstream)
            relay.join(timeout=5)
        finally:
            conn.close()

    @staticmethod
    def _pipe(source, target):
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    return
                target.sendall(data)
        except OSError:
            return

    def close(self):
        self._listener.close()
        self._thread.join(timeout=5)


@pytest.fixture
def http_target():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Pong)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def test_proxy_opener_tunnels_http(monkeypatch, http_target):
    pytest.importorskip("python_socks")
    socks = _FakeSocks5()
    try:
        monkeypatch.setattr(ps, "is_loopback", lambda host: False)
        opener = ps.proxy_opener(
            ps.SocksProxy("127.0.0.1", socks.port, None, None, True)
        )
        with opener.open(
            f"http://127.0.0.1:{http_target.server_port}/", timeout=5
        ) as response:
            assert response.read() == b"pong"
        assert socks.requests == [("127.0.0.1", http_target.server_port)]
    finally:
        socks.close()


def test_loopback_bypasses_proxy(http_target):
    pytest.importorskip("python_socks")
    socks = _FakeSocks5()
    try:
        opener = ps.proxy_opener(
            ps.SocksProxy("127.0.0.1", socks.port, None, None, True)
        )
        with opener.open(
            f"http://127.0.0.1:{http_target.server_port}/", timeout=5
        ) as response:
            assert response.read() == b"pong"
        assert socks.requests == []
    finally:
        socks.close()


def test_llm_query_uses_the_global_opener(monkeypatch):
    pytest.importorskip("python_socks")
    pytest.importorskip("telethon")
    import telegram_get as tg

    class _LLM(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.dumps(
                {"choices": [{"message": {"content": "hi"}}]}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _LLM)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    socks = _FakeSocks5()
    try:
        monkeypatch.setattr(ps, "is_loopback", lambda host: False)
        monkeypatch.setattr(
            urllib.request,
            "_opener",
            ps.proxy_opener(
                ps.SocksProxy("127.0.0.1", socks.port, None, None, True)
            ),
        )
        answer = tg.query_llm(
            f"http://127.0.0.1:{server.server_port}",
            "key",
            "model",
            "prompt",
            "content",
            5.0,
        )
        assert answer == "hi"
        assert socks.requests == [("127.0.0.1", server.server_port)]
    finally:
        socks.close()
        server.shutdown()
        server.server_close()
