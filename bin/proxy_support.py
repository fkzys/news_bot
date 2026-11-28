"""SOCKS5 proxy support for outbound HTTP and Telethon connections.

    SPDX-License-Identifier: AGPL-3.0-or-later

Backed by ``python-socks`` (the same library Telethon uses).  ``socks5://``
resolves the destination locally, ``socks5h://`` lets the proxy resolve it.
Loopback destinations always connect directly, so a proxy never captures the
local publish endpoint (or a test server).

 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import http.client
import ipaddress
import socket
import urllib.request
from typing import NamedTuple, Optional
from urllib.parse import unquote, urlsplit

try:
    from python_socks import (
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
        ProxyType,
    )
    from python_socks.sync import Proxy as _SyncProxy
except ImportError:  # python-socks is optional unless a proxy is configured
    ProxyConnectionError = ProxyError = ProxyTimeoutError = None
    ProxyType = None
    _SyncProxy = None

PROXY_AVAILABLE = ProxyType is not None


class SocksProxy(NamedTuple):
    host: str
    port: int
    username: Optional[str]
    password: Optional[str]
    rdns: bool


def parse_socks_proxy(value: str) -> SocksProxy:
    parts = urlsplit(value)
    if parts.scheme not in ("socks5", "socks5h"):
        raise ValueError(
            f"unsupported proxy scheme {parts.scheme or '(none)'!r}; "
            "use socks5:// or socks5h://"
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"invalid proxy port: {exc}") from exc
    if not parts.hostname or port is None:
        raise ValueError("proxy must be socks5://[user:pass@]host:port")
    return SocksProxy(
        parts.hostname,
        port,
        unquote(parts.username) if parts.username is not None else None,
        unquote(parts.password) if parts.password is not None else None,
        parts.scheme == "socks5h",
    )


def telethon_proxy(proxy: SocksProxy) -> dict:
    """The mapping ``TelegramClient(proxy=...)`` expects."""
    return {
        "proxy_type": "socks5",
        "addr": proxy.host,
        "port": proxy.port,
        "username": proxy.username,
        "password": proxy.password,
        "rdns": proxy.rdns,
    }


def is_loopback(host: str) -> bool:
    host = host.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _connect(proxy: SocksProxy, host: str, port: int, timeout: Optional[float]):
    if _SyncProxy is None:
        raise OSError("python-socks is not installed; install python-socks[asyncio]")
    client = _SyncProxy(
        ProxyType.SOCKS5,
        proxy.host,
        proxy.port,
        username=proxy.username,
        password=proxy.password,
        rdns=proxy.rdns,
    )
    try:
        return client.connect(dest_host=host, dest_port=port, timeout=timeout)
    except (ProxyConnectionError, ProxyTimeoutError):
        raise
    except ProxyError as exc:
        raise OSError(f"proxy error: {exc}") from exc


def _timeout(value):
    return None if value is socket._GLOBAL_DEFAULT_TIMEOUT else value


class _SocksHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, proxy: SocksProxy, **kwargs):
        self._proxy = proxy
        super().__init__(*args, **kwargs)

    def connect(self):
        if is_loopback(self.host):
            super().connect()
            return
        self.sock = _connect(self._proxy, self.host, self.port, _timeout(self.timeout))


class _SocksHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, proxy: SocksProxy, **kwargs):
        self._proxy = proxy
        super().__init__(*args, **kwargs)

    def connect(self):
        if is_loopback(self.host):
            super().connect()
            return
        sock = _connect(self._proxy, self.host, self.port, _timeout(self.timeout))
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _SocksHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, proxy: SocksProxy):
        super().__init__()
        self._proxy = proxy

    def http_open(self, req):
        return self.do_open(
            lambda host, **kwargs: _SocksHTTPConnection(
                host, proxy=self._proxy, **kwargs
            ),
            req,
        )


class _SocksHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, proxy: SocksProxy):
        super().__init__()
        self._proxy = proxy

    def https_open(self, req):
        return self.do_open(
            lambda host, **kwargs: _SocksHTTPSConnection(
                host, proxy=self._proxy, **kwargs
            ),
            req,
            context=self._context,
        )


def proxy_opener(proxy: SocksProxy) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        _SocksHTTPHandler(proxy), _SocksHTTPSHandler(proxy)
    )
