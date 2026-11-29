"""
 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import importlib.util
import json
import os
import queue
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BOT_PATH = REPO_ROOT / "bin" / "telegram_bot.py"


def _load_bot():
    spec = importlib.util.spec_from_file_location("telegram_bot_under_test", BOT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


botmod = _load_bot()


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("TELEGRAM_BOT_"):
            monkeypatch.delenv(name, raising=False)


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.failures = []

    def call(self, method, **params):
        self.calls.append((method, params))
        for index, (failed_method, chat_id, exc) in enumerate(self.failures):
            if failed_method == method and chat_id == params.get("chat_id"):
                self.failures.pop(index)
                raise exc
        return {"message_id": len(self.calls)}

    def sent(self):
        return [
            params
            for method, params in self.calls
            if method == "sendMessage"
        ]


def make_bot(tmp_path, api, tokens="1:secret\n", state=None, language="en"):
    path = tmp_path / "tokens.txt"
    path.write_text(tokens)
    return botmod.Bot(
        api, path, poll_timeout=0.1, state_path=state, language=language
    )


def update(chat_id, text):
    return {"message": {"chat": {"id": chat_id}, "text": text}}


def test_parse_tokens(tmp_path):
    path = tmp_path / "tokens.txt"
    path.write_text(
        "# comment\n"
        "\n"
        "123:alpha\n"
        "-100: beta \n"
        "bad line\n"
        "x:y\n"
        "456:\n"
        "token:shared\n"
        "Token:second\n"
    )
    tokens = botmod.parse_tokens(path)
    assert tokens.by_id == {123: "alpha", -100: "beta"}
    assert tokens.global_tokens == ("shared", "second")


def test_parse_tokens_duplicate_last_wins(tmp_path):
    path = tmp_path / "tokens.txt"
    path.write_text("1:one\n1:two\n")
    tokens = botmod.parse_tokens(path)
    assert tokens.by_id == {1: "two"}
    assert tokens.global_tokens == ()


def test_split_message_short():
    assert botmod.split_message("hello") == ["hello"]
    assert botmod.split_message("") == []


def test_split_message_long_roundtrip():
    text = "a" * 5000
    parts = botmod.split_message(text, 4096)
    assert len(parts) == 2
    assert all(len(part) <= 4096 for part in parts)
    assert "".join(parts) == text


def test_split_message_prefers_newline():
    text = "x" * 100 + "\n" + "y" * 5000
    parts = botmod.split_message(text, 4096)
    assert parts[0] == "x" * 100
    assert "".join(parts) == text


def test_split_message_counts_utf16_units():
    text = "😀" * 3000
    parts = botmod.split_message(text, 4096)
    assert all(botmod._utf16_len(part) <= 4096 for part in parts)
    assert "".join(parts) == text


def test_start_asks_for_token(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.handle_update(update(1, "/start"))
    assert 1 in bot.pending
    assert api.sent()[-1]["text"] == "Token?"


def test_russian_language_switches_messages(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api, language="ru")
    bot.handle_update(update(1, "/start"))
    assert api.sent()[-1]["text"] == "Токен?"
    bot.handle_update(update(1, "secret"))
    assert api.sent()[-1]["text"] == "Токен принят. Подписка активна."
    bot.handle_update(update(1, "/stop"))
    assert api.sent()[-1]["text"] == "Подписка отключена."
    bot.handle_update(update(1, "hello"))
    assert api.sent()[-1]["text"] == "Отправьте /start"


def test_invalid_token_repeats_forever(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.handle_update(update(1, "/start"))
    for _ in range(3):
        bot.handle_update(update(1, "wrong"))
    assert [call["text"] for call in api.sent()].count("Token?") == 4
    assert 1 in bot.pending
    assert not bot.authorized


def test_valid_token_subscribes(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    assert bot.authorized == {1: "secret"}
    assert 1 not in bot.pending
    assert api.sent()[-1]["text"] == "Token accepted. Subscription active."


def test_shared_token_authorizes_any_chat(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api, tokens="token:shared\n")
    for chat_id in (1, 2):
        bot.handle_update(update(chat_id, "/start"))
        bot.handle_update(update(chat_id, "shared"))
    assert bot.authorized == {1: "shared", 2: "shared"}
    assert not bot.pending


def test_shared_token_coexists_with_per_chat_tokens(tmp_path):
    bot = make_bot(tmp_path, FakeAPI(), tokens="1:local\ntoken:shared\n")
    assert bot.check_token(1, "local")
    assert bot.check_token(1, "shared")
    assert bot.check_token(2, "shared")
    assert not bot.check_token(2, "local")


def test_authorized_state_survives_restart(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    assert state.is_file()
    assert "secret" not in state.read_text(encoding="utf-8")
    restarted = make_bot(tmp_path, FakeAPI(), state=state)
    assert restarted.authorized == {1: "secret"}


def test_state_dropped_when_token_changes(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    restarted = make_bot(tmp_path, FakeAPI(), tokens="1:new\n", state=state)
    assert restarted.authorized == {}


def test_state_dropped_when_line_removed(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    restarted = make_bot(tmp_path, FakeAPI(), tokens="", state=state)
    assert restarted.authorized == {}


def test_state_shared_token_survives_restart(tmp_path):
    state = tmp_path / "state.json"
    tokens = "token:shared\n"
    bot = make_bot(tmp_path, FakeAPI(), tokens=tokens, state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "shared"))
    restarted = make_bot(tmp_path, FakeAPI(), tokens=tokens, state=state)
    assert restarted.authorized == {1: "shared"}


def test_state_dropped_when_shared_token_changes(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), tokens="token:shared\n", state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "shared"))
    restarted = make_bot(tmp_path, FakeAPI(), tokens="token:new\n", state=state)
    assert restarted.authorized == {}


def test_state_dropped_when_shared_token_removed(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), tokens="token:shared\n", state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "shared"))
    restarted = make_bot(tmp_path, FakeAPI(), tokens="", state=state)
    assert restarted.authorized == {}


def test_start_revokes_persisted_state(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    bot.handle_update(update(1, "/start"))
    restarted = make_bot(tmp_path, FakeAPI(), state=state)
    assert restarted.authorized == {}


def test_stop_revokes_persisted_state(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), state=state)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    bot.handle_update(update(1, "/stop"))
    restarted = make_bot(tmp_path, FakeAPI(), state=state)
    assert restarted.authorized == {}


def test_unauthenticated_text_prompts_start(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.handle_update(update(1, "hello"))
    assert api.sent()[-1]["text"] == "Send /start"


def test_broadcast_delivers_to_all_authorized(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api, tokens="1:a\n2:b\n")
    bot.authorized = {1: "a", 2: "b"}
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (2, 0)
    assert [call["chat_id"] for call in api.sent()] == [1, 2]


def test_broadcast_keeps_shared_token_chat(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api, tokens="token:shared\n")
    bot.authorized = {1: "shared"}
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (1, 0)


def test_broadcast_revokes_removed_shared_token(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api, tokens="")
    bot.authorized = {1: "shared"}
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (0, 0)
    assert bot.authorized == {}
    assert api.sent() == []


def test_broadcast_revokes_removed_or_changed_token(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api, tokens="1:new\n")
    bot.authorized = {1: "old"}
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (0, 0)
    assert bot.authorized == {}
    assert api.sent() == []


def test_broadcast_removes_blocked_chat(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.authorized = {1: "secret"}
    api.failures.append(
        ("sendMessage", 1, botmod.TelegramError(403, "bot was blocked by the user"))
    )
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (0, 1)
    assert bot.authorized == {}


def test_broadcast_retries_rate_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod.time, "sleep", lambda _seconds: None)
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.authorized = {1: "secret"}
    api.failures.append(
        ("sendMessage", 1, botmod.TelegramError(429, "too many", retry_after=0))
    )
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (1, 0)
    assert len(api.sent()) == 2


def test_broadcast_keeps_chat_on_unrelated_400(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.authorized = {1: "secret"}
    api.failures.append(
        ("sendMessage", 1, botmod.TelegramError(400, "Bad Request: message is too long"))
    )
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (0, 1)
    assert bot.authorized == {1: "secret"}


def test_broadcast_removes_missing_chat_on_400(tmp_path):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.authorized = {1: "secret"}
    api.failures.append(
        ("sendMessage", 1, botmod.TelegramError(400, "Bad Request: chat not found"))
    )
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (0, 1)
    assert bot.authorized == {}


def test_handle_update_survives_bad_token_file(tmp_path):
    api = FakeAPI()
    path = tmp_path / "missing.txt"
    bot = botmod.Bot(api, path, poll_timeout=0.1)
    bot.handle_update(update(1, "/start"))
    bot.handle_update(update(1, "secret"))
    assert api.sent()[-1]["text"] == "Token?"


@pytest.fixture
def publish_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), botmod.PublishHandler)
    server.daemon_threads = True
    server.bot = types.SimpleNamespace(outbox=queue.Queue())
    server.publish_token = "pub"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield server, url
    finally:
        server.shutdown()
        server.server_close()


def _post(url, payload, token="pub"):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Publish-Token"] = token
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.load(response)


def test_publish_queues_text(publish_server):
    server, url = publish_server
    status, body = _post(url + "/publish", {"text": "hello"})
    assert status == 202
    assert body == {"queued": True}
    assert server.bot.outbox.get_nowait() == "hello"


def test_publish_rejects_bad_token(publish_server):
    _, url = publish_server
    with pytest.raises(urllib.error.HTTPError) as info:
        _post(url + "/publish", {"text": "hello"}, token="wrong")
    assert info.value.code == 401


def test_publish_rejects_invalid_json(publish_server):
    _, url = publish_server
    request = urllib.request.Request(
        url + "/publish",
        data=b"{",
        headers={"Content-Type": "application/json", "X-Publish-Token": "pub"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(request, timeout=5)
    assert info.value.code == 400


def test_publish_rejects_empty_text(publish_server):
    _, url = publish_server
    with pytest.raises(urllib.error.HTTPError) as info:
        _post(url + "/publish", {"text": "   "})
    assert info.value.code == 400


def test_publish_unknown_path(publish_server):
    _, url = publish_server
    with pytest.raises(urllib.error.HTTPError) as info:
        _post(url + "/nope", {"text": "hello"})
    assert info.value.code == 404


def test_health(publish_server):
    _, url = publish_server
    with urllib.request.urlopen(url + "/health", timeout=5) as response:
        assert response.status == 200
        assert json.load(response) == {"ok": True, "worker": "alive"}


def test_health_reports_dead_worker():
    server = ThreadingHTTPServer(("127.0.0.1", 0), botmod.PublishHandler)
    server.daemon_threads = True
    server.bot = types.SimpleNamespace(
        outbox=queue.Queue(), sender_alive=lambda: False
    )
    server.publish_token = "pub"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.urlopen(url + "/health", timeout=5)
        assert info.value.code == 503
        assert json.load(info.value) == {"ok": False, "worker": "dead"}
    finally:
        server.shutdown()
        server.server_close()


def test_parser_defaults():
    args = botmod.build_parser().parse_args([])

    assert args.listen_host == "127.0.0.1"
    assert args.listen_port == 8787
    assert args.api_base == "https://api.telegram.org"
    assert args.poll_timeout == 25
    assert args.language == "en"


def test_parser_reads_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TOK")
    monkeypatch.setenv("TELEGRAM_BOT_TOKENS_FILE", "/tmp/tokens")
    monkeypatch.setenv("TELEGRAM_BOT_STATE_FILE", "/tmp/state.json")
    monkeypatch.setenv("TELEGRAM_BOT_LISTEN_HOST", "0.0.0.0")
    monkeypatch.setenv("TELEGRAM_BOT_LISTEN_PORT", "9999")
    monkeypatch.setenv("TELEGRAM_BOT_PUBLISH_TOKEN", "PUB")
    monkeypatch.setenv("TELEGRAM_BOT_API_BASE", "http://localhost")
    monkeypatch.setenv("TELEGRAM_BOT_POLL_TIMEOUT", "5")
    monkeypatch.setenv("TELEGRAM_BOT_LANGUAGE", "ru")

    args = botmod.build_parser().parse_args([])

    assert args.token == "TOK"
    assert args.tokens_file == "/tmp/tokens"
    assert args.state_file == "/tmp/state.json"
    assert args.listen_host == "0.0.0.0"
    assert args.listen_port == 9999
    assert args.publish_token == "PUB"
    assert args.api_base == "http://localhost"
    assert args.poll_timeout == 5.0
    assert args.language == "ru"


def test_is_loopback():
    for host in ("127.0.0.1", "127.8.8.8", "localhost", "::1"):
        assert botmod.is_loopback(host)
    for host in ("0.0.0.0", "::", "10.0.0.5", "example.com"):
        assert not botmod.is_loopback(host)


def test_listen_security_allows_loopback_without_token():
    assert botmod.listen_security_error("127.0.0.1", None) is None


def test_listen_security_requires_token_on_external_hosts():
    for host in ("0.0.0.0", "::", "10.0.0.5"):
        assert botmod.listen_security_error(host, None) is not None
        assert botmod.listen_security_error(host, "tok") is None


def test_main_rejects_non_loopback_without_token(tmp_path, monkeypatch, capsys):
    tokens = tmp_path / "tokens.txt"
    tokens.write_text("1:x\n")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "telegram_bot.py",
            "--token", "T",
            "--tokens-file", str(tokens),
            "--listen-host", "0.0.0.0",
        ],
    )
    with pytest.raises(SystemExit):
        botmod.main()
    assert "publish-token" in capsys.readouterr().err


def test_main_rejects_non_socks_proxy(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        ["telegram_bot.py", "--socks-proxy", "http://127.0.0.1:1080"],
    )
    with pytest.raises(SystemExit):
        botmod.main()
    assert "socks5" in capsys.readouterr().err


def test_send_survives_network_error(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod.time, "sleep", lambda _seconds: None)
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    api.failures.append(("sendMessage", 1, botmod.TelegramNetworkError("reset")))
    bot.send(1, "hi")
    assert len(api.sent()) == 1


def test_broadcast_retries_network_error_then_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod.time, "sleep", lambda _seconds: None)
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.authorized = {1: "secret"}
    api.failures.append(("sendMessage", 1, botmod.TelegramNetworkError("reset")))
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (1, 0)
    assert len(api.sent()) == 2


def test_broadcast_gives_up_after_repeated_network_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod.time, "sleep", lambda _seconds: None)
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    bot.authorized = {1: "secret"}
    for _ in range(botmod.MAX_SEND_ATTEMPTS + 2):
        api.failures.append(("sendMessage", 1, botmod.TelegramNetworkError("reset")))
    delivered, failed = bot.broadcast("hello")
    assert (delivered, failed) == (0, 1)
    assert bot.authorized == {1: "secret"}
    assert len(api.sent()) == botmod.MAX_SEND_ATTEMPTS


def test_send_loop_survives_broadcast_error(tmp_path, monkeypatch):
    api = FakeAPI()
    bot = make_bot(tmp_path, api)
    seen = []
    calls = {"n": 0}

    def flaky(text):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        seen.append(text)

    monkeypatch.setattr(bot, "broadcast", flaky)
    bot.outbox.put("one")
    bot.outbox.put("two")
    deadline = time.time() + 5
    while time.time() < deadline and not seen:
        time.sleep(0.01)
    assert seen == ["two"]
    assert bot.sender_alive()


def test_concurrent_mutation_and_save_is_locked(tmp_path):
    state = tmp_path / "state.json"
    bot = make_bot(tmp_path, FakeAPI(), tokens="1:secret\n", state=state)
    stop = threading.Event()
    errors = []

    def save_loop():
        try:
            while not stop.is_set():
                bot._save_state()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def update_loop():
        try:
            while not stop.is_set():
                bot.handle_update(update(1, "/start"))
                bot.handle_update(update(1, "secret"))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=save_loop, daemon=True),
        threading.Thread(target=update_loop, daemon=True),
    ]
    for thread in threads:
        thread.start()
    time.sleep(0.3)
    stop.set()
    for thread in threads:
        thread.join(timeout=5)
    assert errors == []
