#!/usr/bin/env python3
"""Telegram bot that broadcasts LLM output to authorized users.

The bot long-polls the Bot API and exposes a localhost-only HTTP endpoint:

    POST http://127.0.0.1:8787/publish
    {"text": "..."}
    X-Publish-Token: <optional shared secret>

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

TELEGRAM_LIMIT = 4096
MAX_PUBLISH_BYTES = 1 << 20
DEFAULT_TOKENS_FILE = "~/.config/telegram_bot/tokens.txt"
DEFAULT_STATE_FILE = "~/.local/state/telegram_bot/authorized.json"


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Return an environment value, treating an empty string as unset."""
    value = os.environ.get(name)
    return value if value else default


def log(message: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", file=sys.stderr, flush=True)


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
                body = json.load(response)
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
    ) -> None:
        self.api = api
        self.tokens_path = tokens_path
        self.poll_timeout = poll_timeout
        self.state_path = state_path
        self.authorized: Dict[int, str] = {}
        self.pending: Set[int] = set()
        self._load_state()
        self.outbox: "queue.Queue[Optional[str]]" = queue.Queue()
        threading.Thread(target=self._send_loop, daemon=True).start()

    def close(self) -> None:
        self.outbox.put(None)

    def _send_loop(self) -> None:
        while True:
            text = self.outbox.get()
            if text is None:
                return
            try:
                self.broadcast(text)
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
        except TelegramError as exc:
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
            self.pending.add(chat_id)
            if self.authorized.pop(chat_id, None) is not None:
                self._save_state()
            self.send(chat_id, "Токен?")
            return
        if chat_id in self.pending:
            if self.check_token(chat_id, text):
                self.authorized[chat_id] = text
                self.pending.discard(chat_id)
                self._save_state()
                self.send(chat_id, "Токен принят. Подписка активна.")
            else:
                log(f"invalid token from chat {chat_id}")
                self.send(chat_id, "Токен?")
            return
        if chat_id in self.authorized:
            if text.startswith("/stop"):
                self.authorized.pop(chat_id, None)
                self._save_state()
                self.send(chat_id, "Подписка отключена.")
            return
        self.send(chat_id, "Отправьте /start")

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
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                log(f"getUpdates network error: {getattr(exc, 'reason', exc)}")
                stop.wait(5)
                continue
            for update in updates or []:
                offset = update.get("update_id", 0) + 1
                try:
                    self.handle_update(update)
                except Exception as exc:  # keep the bot alive
                    log(f"update handling failed: {exc}")

    def broadcast(self, text: str) -> Tuple[int, int]:
        current = self._current_tokens()
        delivered = 0
        failed = 0
        changed = False
        for chat_id, token in list(self.authorized.items()):
            if current.by_id.get(chat_id) != token and token not in current.global_tokens:
                self.authorized.pop(chat_id, None)
                changed = True
                log(f"revoked {chat_id}: token removed or changed")
                continue
            for part in split_message(text):
                for _ in range(3):
                    try:
                        self.api.call(
                            "sendMessage",
                            chat_id=chat_id,
                            text=part,
                            disable_web_page_preview=True,
                        )
                        delivered += 1
                        break
                    except TelegramError as exc:
                        if exc.code == 429:
                            wait = exc.retry_after or 1
                            log(f"rate limited on {chat_id}, waiting {wait:g}s")
                            time.sleep(wait)
                            continue
                        if exc.code == 403 or (
                            exc.code == 400
                            and any(
                                marker in exc.description.lower()
                                for marker in (
                                    "chat not found",
                                    "bot was blocked",
                                    "bot was kicked",
                                    "user is deactivated",
                                    "peer_id_invalid",
                                )
                            )
                        ):
                            self.authorized.pop(chat_id, None)
                            changed = True
                        log(f"sendMessage to {chat_id} failed: {exc}")
                        failed += 1
                        break
        if changed:
            self._save_state()
        if not delivered and not failed:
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
            self._reply(200, {"ok": True})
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
        "--poll-timeout",
        type=float,
        default=env("TELEGRAM_BOT_POLL_TIMEOUT", 25),
        help="Long-poll timeout in seconds (default: 25; env: TELEGRAM_BOT_POLL_TIMEOUT)",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if not args.token:
        parser.error("--token (or TELEGRAM_BOT_TOKEN) is required")
    tokens_path = Path(args.tokens_file).expanduser()
    if not tokens_path.is_file():
        parser.error(f"tokens file not found: {tokens_path}")
    mode = tokens_path.stat().st_mode & 0o777
    if mode & 0o077:
        log(f"warning: {tokens_path} is accessible by group/others (mode {mode:o})")

    api = TelegramAPI(args.token, args.api_base, args.poll_timeout + 10)
    try:
        me = api.call("getMe")
    except (TelegramError, urllib.error.URLError) as exc:
        sys.exit(f"getMe failed: {exc}")
    log(f"bot @{(me or {}).get('username', '?')} ready")

    bot = Bot(api, tokens_path, args.poll_timeout, Path(args.state_file).expanduser())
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
