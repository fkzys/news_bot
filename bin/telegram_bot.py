#!/usr/bin/env python3
"""
Telegram bot that broadcasts LLM output to authorized users.

The bot long-polls the Bot API and exposes a localhost-only HTTP endpoint:

    POST http://127.0.0.1:8787/publish
    {"text": "..."}
    X-Publish-Token: <shared secret; generated at install>

Authorization is a plain-text file with ``chat_id:token`` lines; a
``token:secret`` line is a shared token valid for any chat.  On /start the bot
asks for the token; an invalid token is rejected and the prompt repeats.
Removing or changing a line revokes the subscription on the next broadcast.
Authorized chats are persisted as token hashes, so a restart does not require
re-authentication.

 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import argparse
import hashlib
import hmac
import json
import os
import queue
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from proxy_support import PROXY_AVAILABLE, parse_socks_proxy, proxy_opener

TELEGRAM_LIMIT = 4096
MAX_PUBLISH_BYTES = 1 << 20
DEFAULT_TOKENS_FILE = "~/.config/telegram_bot/tokens.txt"
DEFAULT_STATE_FILE = "~/.local/state/telegram_bot/authorized.json"
MAX_SEND_ATTEMPTS = 3
MAX_SEND_DELAY = 30.0
GONE_MARKERS = (
    "chat not found",
    "bot was blocked",
    "bot was kicked",
    "user is deactivated",
    "peer_id_invalid",
)
LANGUAGES = ("en", "ru")
DEFAULT_LANGUAGE = "en"
MESSAGES = {
    "en": {
        "ask_token": "Token?",
        "token_accepted": "Token accepted. Subscription active.",
        "subscription_disabled": "Subscription disabled.",
        "send_start": "Send /start",
    },
    "ru": {
        "ask_token": "Токен?",
        "token_accepted": "Токен принят. Подписка активна.",
        "subscription_disabled": "Подписка отключена.",
        "send_start": "Отправьте /start",
    },
}


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Return an environment value, treating an empty string as unset."""
    value = os.environ.get(name)
    return value if value else default


def log(message: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", file=sys.stderr, flush=True)


def is_loopback(host: str) -> bool:
    return host in ("localhost", "::1") or host.startswith("127.")


def listen_security_error(host: str, publish_token: Optional[str]) -> Optional[str]:
    """Reject a non-loopback bind that has no publish token."""
    if not is_loopback(host) and not publish_token:
        return (
            f"--publish-token is required to listen on {host} "
            "(or keep --listen-host on loopback)"
        )
    return None


class Tokens(NamedTuple):
    by_id: Dict[int, str]
    global_tokens: Tuple[str, ...]


def parse_tokens(path: Path) -> Tokens:
    by_id: Dict[int, str] = {}
    global_tokens: List[str] = []
    with open(path, encoding="utf-8") as handle:
        for lineno, raw in enumerate(handle, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if ":" not in line:
                log(f"{path}:{lineno}: expected chat_id:token or token:secret, skipped")
                continue
            raw_id, token = line.split(":", 1)
            token = token.strip()
            if not token:
                log(f"{path}:{lineno}: empty token, skipped")
                continue
            key = raw_id.strip()
            if key.lower() == "token":
                global_tokens.append(token)
                continue
            try:
                chat_id = int(key)
            except ValueError:
                log(f"{path}:{lineno}: invalid chat id, skipped")
                continue
            by_id[chat_id] = token
    return Tokens(by_id, tuple(global_tokens))


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> List[str]:
    if _utf16_len(text) <= limit:
        return [text] if text else []
    parts: List[str] = []
    rest = text
    while _utf16_len(rest) > limit:
        low, high = 0, len(rest)
        while low < high:
            middle = (low + high + 1) // 2
            if _utf16_len(rest[:middle]) <= limit:
                low = middle
            else:
                high = middle - 1
        cut = low
        newline = rest.rfind("\n", 0, cut)
        if newline > 0:
            cut = newline
        else:
            space = rest.rfind(" ", 0, cut)
            if space > 0:
                cut = space
        if cut <= 0:
            cut = max(1, low)
        parts.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        parts.append(rest)
    return parts


class TelegramError(Exception):
    def __init__(
        self, code: int, description: str, retry_after: Optional[float] = None
    ) -> None:
        super().__init__(f"HTTP {code}: {description}")
        self.code = code
        self.description = description
        self.retry_after = retry_after


class TelegramNetworkError(Exception):
    """A transport-level failure: no HTTP response, a timeout or a bad body."""


class TelegramAPI:
    def __init__(self, token: str, base_url: str, timeout: float) -> None:
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def call(self, method: str, **params):
        url = f"{self.base_url}/bot{self.token}/{method}"
        data = json.dumps(params).encode("utf-8")
        request = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                try:
                    body = json.load(response)
                except ValueError as exc:
                    raise TelegramNetworkError(
                        f"{method}: invalid JSON response"
                    ) from exc
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(detail)
            except ValueError:
                payload = {}
            retry_after = payload.get("parameters", {}).get("retry_after")
            raise TelegramError(
                exc.code, payload.get("description", detail or exc.reason), retry_after
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise TelegramNetworkError(f"{method}: {reason}") from exc
        if not body.get("ok"):
            retry_after = body.get("parameters", {}).get("retry_after")
            raise TelegramError(
                body.get("error_code", 0),
                body.get("description", "unknown error"),
                retry_after,
            )
        return body.get("result")


class Bot:
    def __init__(
        self,
        api: TelegramAPI,
        tokens_path: Path,
        poll_timeout: float,
        state_path: Optional[Path] = None,
        language: str = DEFAULT_LANGUAGE,
    ) -> None:
        self.api = api
        self.tokens_path = tokens_path
        self.poll_timeout = poll_timeout
        self.state_path = state_path
        self.language = language
        self.messages = MESSAGES[language]
        self._lock = threading.RLock()
        self.authorized: Dict[int, str] = {}
        self.pending: Set[int] = set()
        self._load_state()
        self.outbox: "queue.Queue[Optional[str]]" = queue.Queue()
        self.sender_thread = threading.Thread(
            target=self._send_loop, name="broadcast", daemon=True
        )
        self.sender_thread.start()

    def sender_alive(self) -> bool:
        return self.sender_thread.is_alive()

    def close(self) -> None:
        self.outbox.put(None)

    def _send_loop(self) -> None:
        while True:
            text = self.outbox.get()
            if text is None:
                return
            try:
                self.broadcast(text)
            except Exception as exc:  # never let the worker thread die
                log(f"broadcast failed, dropping {len(text)} chars: {exc!r}")
            finally:
                self.outbox.task_done()

    def send(self, chat_id: int, text: str) -> None:
        try:
            self.api.call(
                "sendMessage",
                chat_id=chat_id,
                text=text,
                disable_web_page_preview=True,
            )
        except (TelegramError, TelegramNetworkError) as exc:
            log(f"sendMessage to {chat_id} failed: {exc}")

    def _current_tokens(self) -> Tokens:
        try:
            return parse_tokens(self.tokens_path)
        except OSError as exc:
            log(f"cannot read {self.tokens_path}: {exc}")
            return Tokens({}, ())

    def check_token(self, chat_id: int, token: str) -> bool:
        tokens = self._current_tokens()
        expected = tokens.by_id.get(chat_id)
        if expected and hmac.compare_digest(token, expected):
            return True
        return any(
            hmac.compare_digest(token, global_token)
            for global_token in tokens.global_tokens
        )

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _load_state(self) -> None:
        if self.state_path is None or not self.state_path.is_file():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log(f"cannot read state {self.state_path}: {exc}")
            return
        if not isinstance(raw, dict):
            log(f"ignoring malformed state {self.state_path}")
            return
        current = self._current_tokens()
        restored = 0
        for key, digest in raw.items():
            try:
                chat_id = int(key)
            except (TypeError, ValueError):
                continue
            if not isinstance(digest, str):
                continue
            candidates = []
            if chat_id in current.by_id:
                candidates.append(current.by_id[chat_id])
            candidates.extend(current.global_tokens)
            for token in candidates:
                if hmac.compare_digest(self._hash(token), digest):
                    self.authorized[chat_id] = token
                    restored += 1
                    break
        if restored:
            log(f"restored {restored} authorized chat(s)")

    def _save_state(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with self._lock:
                payload = {
                    str(chat_id): self._hash(token)
                    for chat_id, token in self.authorized.items()
                }
            temp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
            temp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
            os.chmod(temp, 0o600)
            os.replace(temp, self.state_path)
        except OSError as exc:
            log(f"cannot save state {self.state_path}: {exc}")

    def handle_update(self, update: dict) -> None:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = (message.get("text") or "").strip()
        if chat_id is None:
            return
        if text.startswith("/start"):
            log(f"/start from chat {chat_id}")
            with self._lock:
                self.pending.add(chat_id)
                was_authorized = self.authorized.pop(chat_id, None) is not None
            if was_authorized:
                self._save_state()
            self.send(chat_id, self.messages["ask_token"])
            return
        if chat_id in self.pending:
            if self.check_token(chat_id, text):
                with self._lock:
                    self.authorized[chat_id] = text
                    self.pending.discard(chat_id)
                self._save_state()
                self.send(chat_id, self.messages["token_accepted"])
            else:
                log(f"invalid token from chat {chat_id}")
                self.send(chat_id, self.messages["ask_token"])
            return
        if chat_id in self.authorized:
            if text.startswith("/stop"):
                with self._lock:
                    self.authorized.pop(chat_id, None)
                self._save_state()
                self.send(chat_id, self.messages["subscription_disabled"])
            return
        self.send(chat_id, self.messages["send_start"])

    def run(self, stop: threading.Event) -> None:
        offset: Optional[int] = None
        while not stop.is_set():
            params = {"timeout": self.poll_timeout, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            try:
                updates = self.api.call("getUpdates", **params)
            except TelegramError as exc:
                log(f"getUpdates failed: {exc}")
                stop.wait(exc.retry_after or 5)
                continue
            except TelegramNetworkError as exc:
                log(f"getUpdates network error: {exc}")
                stop.wait(5)
                continue
            for update in updates or []:
                offset = update.get("update_id", 0) + 1
                try:
                    self.handle_update(update)
                except Exception as exc:  # keep the bot alive
                    log(f"update handling failed: {exc}")

    def _chat_gone(self, description: str) -> bool:
        return any(marker in description.lower() for marker in GONE_MARKERS)

    def _send_with_retry(self, chat_id: int, part: str) -> str:
        attempt = 0
        wait = 1.0
        while True:
            try:
                self.api.call(
                    "sendMessage",
                    chat_id=chat_id,
                    text=part,
                    disable_web_page_preview=True,
                )
                return "ok"
            except TelegramError as exc:
                if exc.code == 403 or (
                    exc.code == 400 and self._chat_gone(exc.description)
                ):
                    log(f"sendMessage to {chat_id} failed: {exc}")
                    return "revoked"
                if exc.code == 429 and attempt + 1 < MAX_SEND_ATTEMPTS:
                    delay = exc.retry_after or wait
                    log(f"rate limited on {chat_id}, waiting {delay:g}s")
                    time.sleep(delay)
                    attempt += 1
                    wait = min(wait * 2, MAX_SEND_DELAY)
                    continue
                log(f"sendMessage to {chat_id} failed: {exc}")
                return "failed"
            except TelegramNetworkError as exc:
                if attempt + 1 < MAX_SEND_ATTEMPTS:
                    log(f"network error sending to {chat_id}: {exc}; retry in {wait:g}s")
                    time.sleep(wait)
                    attempt += 1
                    wait = min(wait * 2, MAX_SEND_DELAY)
                    continue
                log(f"sendMessage to {chat_id} failed: {exc}")
                return "failed"

    def _deliver(self, chat_id: int, text: str) -> str:
        for part in split_message(text):
            outcome = self._send_with_retry(chat_id, part)
            if outcome != "ok":
                return outcome
        return "ok"

    def broadcast(self, text: str) -> Tuple[int, int]:
        current = self._current_tokens()
        with self._lock:
            recipients = list(self.authorized.items())
        delivered = 0
        failed = 0
        revoked: List[int] = []
        for chat_id, token in recipients:
            if current.by_id.get(chat_id) != token and token not in current.global_tokens:
                revoked.append(chat_id)
                log(f"revoked {chat_id}: token removed or changed")
                continue
            outcome = self._deliver(chat_id, text)
            if outcome == "ok":
                delivered += 1
            else:
                failed += 1
                if outcome == "revoked":
                    revoked.append(chat_id)
        if revoked:
            with self._lock:
                for chat_id in revoked:
                    self.authorized.pop(chat_id, None)
            self._save_state()
        if not delivered and not failed and not revoked:
            log("publish: no authorized subscribers")
        return delivered, failed


class PublishHandler(BaseHTTPRequestHandler):
    server_version = "telegram_bot/1.0"

    def _reply(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            bot = getattr(self.server, "bot", None)
            check = getattr(bot, "sender_alive", None)
            alive = True if check is None else check()
            self._reply(
                200 if alive else 503,
                {"ok": alive, "worker": "alive" if alive else "dead"},
            )
        else:
            self._reply(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/publish":
            self._reply(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._reply(400, {"error": "invalid Content-Length"})
            return
        if length <= 0 or length > MAX_PUBLISH_BYTES:
            self._reply(413, {"error": "invalid body size"})
            return
        expected = getattr(self.server, "publish_token", None)
        if expected:
            got = self.headers.get("X-Publish-Token", "")
            if not hmac.compare_digest(got, expected):
                self._reply(401, {"error": "invalid publish token"})
                return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw)
        except ValueError:
            self._reply(400, {"error": "invalid JSON"})
            return
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            self._reply(400, {"error": "text is required"})
            return
        self.server.bot.outbox.put(text)
        self._reply(202, {"queued": True})

    def log_message(self, fmt: str, *args) -> None:
        log(f"publish: {fmt % args}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Broadcast LLM output to Telegram users authorized by a token file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
tokens file:
  123456789:secret-token   per-chat token
  token:shared-secret      shared token, any chat

publish:
  curl -X POST http://127.0.0.1:8787/publish \\
       -H 'Content-Type: application/json' \\
       -H 'X-Publish-Token: secret' \\
       -d '{"text":"hello"}'
""",
    )
    parser.add_argument(
        "--token",
        default=env("TELEGRAM_BOT_TOKEN"),
        help="Bot API token (env: TELEGRAM_BOT_TOKEN)",
    )
    parser.add_argument(
        "--tokens-file",
        default=env("TELEGRAM_BOT_TOKENS_FILE", DEFAULT_TOKENS_FILE),
        help=f"chat_id:token file (default: {DEFAULT_TOKENS_FILE}; "
             "env: TELEGRAM_BOT_TOKENS_FILE)",
    )
    parser.add_argument(
        "--state-file",
        default=env("TELEGRAM_BOT_STATE_FILE", DEFAULT_STATE_FILE),
        help=f"authorized-chat state file (default: {DEFAULT_STATE_FILE}; "
             "env: TELEGRAM_BOT_STATE_FILE)",
    )
    parser.add_argument(
        "--listen-host",
        default=env("TELEGRAM_BOT_LISTEN_HOST", "127.0.0.1"),
        help="Publish endpoint bind address (default: 127.0.0.1; "
             "env: TELEGRAM_BOT_LISTEN_HOST)",
    )
    parser.add_argument(
        "--listen-port",
        type=int,
        default=env("TELEGRAM_BOT_LISTEN_PORT", 8787),
        help="Publish endpoint port (default: 8787; env: TELEGRAM_BOT_LISTEN_PORT)",
    )
    parser.add_argument(
        "--publish-token",
        default=env("TELEGRAM_BOT_PUBLISH_TOKEN"),
        help="Require this X-Publish-Token header (env: TELEGRAM_BOT_PUBLISH_TOKEN)",
    )
    parser.add_argument(
        "--api-base",
        default=env("TELEGRAM_BOT_API_BASE", "https://api.telegram.org"),
        help="Bot API base URL (default: https://api.telegram.org; "
             "env: TELEGRAM_BOT_API_BASE)",
    )
    parser.add_argument(
        "--socks-proxy", metavar="URL",
        default=env("TELEGRAM_BOT_SOCKS_PROXY"),
        help="Route Bot API traffic through a SOCKS5 proxy, e.g. "
             "socks5h://user:pass@127.0.0.1:1080 (env: TELEGRAM_BOT_SOCKS_PROXY)",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=env("TELEGRAM_BOT_POLL_TIMEOUT", 25),
        help="Long-poll timeout in seconds (default: 25; env: TELEGRAM_BOT_POLL_TIMEOUT)",
    )
    parser.add_argument(
        "--language",
        choices=LANGUAGES,
        default=env("TELEGRAM_BOT_LANGUAGE", DEFAULT_LANGUAGE),
        help=f"Language of the bot's own messages, one of {', '.join(LANGUAGES)} "
             f"(default: {DEFAULT_LANGUAGE}; env: TELEGRAM_BOT_LANGUAGE)",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.language not in MESSAGES:
        parser.error(f"unsupported language: {args.language}")
    if args.socks_proxy:
        try:
            proxy = parse_socks_proxy(args.socks_proxy)
        except ValueError as exc:
            parser.error(str(exc))
        if not PROXY_AVAILABLE:
            parser.error("python-socks is not installed; cannot use --socks-proxy")
        urllib.request.install_opener(proxy_opener(proxy))
    if not args.token:
        parser.error("--token (or TELEGRAM_BOT_TOKEN) is required")
    tokens_path = Path(args.tokens_file).expanduser()
    if not tokens_path.is_file():
        parser.error(f"tokens file not found: {tokens_path}")
    mode = tokens_path.stat().st_mode & 0o777
    if mode & 0o077:
        log(f"warning: {tokens_path} is accessible by group/others (mode {mode:o})")

    error = listen_security_error(args.listen_host, args.publish_token)
    if error:
        parser.error(error)
    if not args.publish_token:
        log("warning: /publish has no token; any local process can broadcast")

    api = TelegramAPI(args.token, args.api_base, args.poll_timeout + 10)
    try:
        me = api.call("getMe")
    except (TelegramError, urllib.error.URLError) as exc:
        sys.exit(f"getMe failed: {exc}")
    log(f"bot @{(me or {}).get('username', '?')} ready")

    bot = Bot(api, tokens_path, args.poll_timeout, Path(args.state_file).expanduser(),
              language=args.language)
    server = ThreadingHTTPServer((args.listen_host, args.listen_port), PublishHandler)
    server.daemon_threads = True
    server.bot = bot
    server.publish_token = args.publish_token
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"publish endpoint: http://{args.listen_host}:{args.listen_port}/publish")

    stop = threading.Event()

    def shutdown(signum, frame) -> None:
        log(f"signal {signum}, stopping")
        stop.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        bot.run(stop)
    finally:
        server.shutdown()
        server.server_close()
        bot.close()


if __name__ == "__main__":
    main()
