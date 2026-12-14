"""
 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import argparse
import asyncio
import importlib.util
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("telethon")

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "bin" / "telegram_get.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("telegram_get_under_test", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tg = _load_script()


def _answer(text):
    return 200, {"choices": [{"message": {"content": text}}]}


class FakeLLM:
    def __init__(self):
        self.counts = {}
        self.requests = []
        self.routes = {}
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def _handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                path = self.path
                owner.counts[path] = owner.counts.get(path, 0) + 1
                request = {
                    "path": path,
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(raw) if raw else None,
                }
                owner.requests.append(request)
                route = owner.routes.get(path)
                if route is None:
                    code, payload = _answer("OK")
                else:
                    code, payload = route(owner.counts[path], request)
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        return Handler

    def url(self, name):
        return f"http://127.0.0.1:{self._httpd.server_port}/{name}"

    def _path(self, name):
        return f"/{name}/chat/completions"

    def route(self, name, handler):
        self.routes[self._path(name)] = handler

    def count(self, name):
        return self.counts.get(self._path(name), 0)

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def llm():
    server = FakeLLM()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("TELEGRAM_GET_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("NO_PROXY", "*")


def _endpoint(server, name):
    return tg.chat_completions_url(server.url(name))


def _candidates(*specs):
    return [tg.Candidate(endpoint, key, model) for endpoint, key, model in specs]


def _range_args(start=None, end=None, days=0, hours=0, minutes=0, seconds=0):
    return argparse.Namespace(
        start=start,
        end=end,
        offset_days=days,
        offset_hours=hours,
        offset_minutes=minutes,
        offset_seconds=seconds,
    )


def _message(text="", media=None, document=None, date=None):
    return SimpleNamespace(
        text=text,
        media=media,
        document=document,
        date=date or datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc),
    )


def _media(cls, **fields):
    media = object.__new__(cls)
    for name, value in fields.items():
        setattr(media, name, value)
    return media


def _attribute(cls, **fields):
    attr = object.__new__(cls)
    for name, value in fields.items():
        setattr(attr, name, value)
    return attr


def _document_message(*attributes):
    document = object.__new__(tg.types.Document)
    document.attributes = list(attributes)
    document.mime_type = "application/octet-stream"
    media = object.__new__(tg.types.MessageMediaDocument)
    media.document = document
    return _message(media=media, document=document)


def _set_argv(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["telegram_get.py", *argv])


def _run_main(monkeypatch, argv):
    _set_argv(monkeypatch, argv)
    with pytest.raises(SystemExit) as exc_info:
        tg.main()
    return exc_info.value.code


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("https://api.example.com/v1", "https://api.example.com/v1/chat/completions"),
        ("https://api.example.com/v1/", "https://api.example.com/v1/chat/completions"),
        (
            "https://api.example.com/v1/chat/completions",
            "https://api.example.com/v1/chat/completions",
        ),
        (
            "https://api.example.com/v1/chat/completions/",
            "https://api.example.com/v1/chat/completions",
        ),
        ("http://localhost:11434/v1", "http://localhost:11434/v1/chat/completions"),
        ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/chat/completions"),
    ],
)
def test_chat_completions_url(endpoint, expected):
    assert tg.chat_completions_url(endpoint) == expected


def _build(endpoints, keys, models, priority="model", all_models=False, effort=None):
    return tg.build_candidates(
        tg.parse_endpoint_groups(endpoints),
        keys,
        tg.parse_model_groups(models),
        priority,
        all_models,
        effort,
    )


def _pairs(candidates):
    return [(c.endpoint, c.model) for c in candidates]


def test_split_top_level_keeps_groups_intact():
    assert tg.split_top_level("a, b") == ["a", "b"]
    assert tg.split_top_level("[a,b],c") == ["[a,b]", "c"]
    assert tg.split_top_level('[{"model": "m1", "effort": "high"}, "m2"]') == [
        '[{"model": "m1", "effort": "high"}, "m2"]'
    ]


def test_split_top_level_ignores_quotes_outside_objects():
    assert tg.split_top_level("http://h/it's,v1") == ["http://h/it's", "v1"]
    assert tg.split_top_level("don't,panic") == ["don't", "panic"]


@pytest.mark.parametrize("value", ["[a,b", "a]", '{"model": "m1}'])
def test_split_top_level_rejects_unbalanced_values(value):
    with pytest.raises(ValueError):
        tg.split_top_level(value)


def test_parse_endpoint_groups_splits_brackets():
    assert tg.parse_endpoint_groups(["[https://a/v1,https://b/v1],https://c/v1"]) == [
        ["https://a/v1", "https://b/v1"],
        ["https://c/v1"],
    ]


def test_parse_model_groups_accepts_objects_and_groups():
    groups = tg.parse_model_groups(['[{"model": "m1", "effort": "high"}, "m2"],m3'])

    assert groups == [
        [tg.ModelSpec("m1", "high"), tg.ModelSpec("m2")],
        [tg.ModelSpec("m3")],
    ]


def test_parse_model_spec_reads_effort():
    assert tg.parse_model_spec("m") == tg.ModelSpec("m", None)
    assert tg.parse_model_spec('{"model": "m", "effort": "low"}') == tg.ModelSpec("m", "low")
    assert tg.parse_model_spec('{"model": "m", "effort": null}') == tg.ModelSpec("m", "")


def test_parse_model_groups_unescapes_quoted_names():
    assert tg.parse_model_groups(['["a\\"b"]']) == [[tg.ModelSpec('a"b')]]


def test_single_quotes_are_literal():
    assert tg.parse_model_groups(["['m1']"]) == [[tg.ModelSpec("'m1'")]]


@pytest.mark.parametrize(
    "value",
    [
        '{"effort": "low"}',
        '{"model": "m", "reasoning": "high"}',
        '{"model": "m", "effort": 3}',
        '{"model": "m"',
    ],
)
def test_parse_model_spec_rejects_invalid_objects(value):
    with pytest.raises(ValueError):
        tg.parse_model_spec(value)


def test_parse_endpoint_groups_rejects_objects():
    with pytest.raises(ValueError, match="valid endpoint"):
        tg.parse_endpoint_groups(['{"url": "https://a/v1"}'])


def test_models_pair_with_endpoints():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k"], ["m1", "m2"]
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m2"),
    ]


def test_single_model_is_reused_for_every_endpoint():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k"], ["m"]
    )

    assert [c.model for c in candidates] == ["m", "m"]


def test_model_count_must_match_endpoints():
    with pytest.raises(ValueError, match="once per --llm-endpoint"):
        _build(
            ["https://a/v1", "https://b/v1"], ["k"], ["m1", "m2", "m3"]
        )


def test_grouped_endpoints_pair_with_models():
    candidates = _build(
        ["[https://a/v1,https://b/v1],https://c/v1"], ["k"], ["m1", "m2"]
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://c/v1/chat/completions", "m2"),
    ]


def test_grouped_models_pair_with_endpoints():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k"], ["m1,[m2,m3]"]
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m2"),
        ("https://b/v1/chat/completions", "m3"),
    ]


def test_grouped_values_pair_by_position():
    candidates = _build(
        ["[https://a/v1,https://b/v1],https://c/v1"], ["k"],
        ["m1,[m2,m3]"],
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://c/v1/chat/completions", "m2"),
        ("https://c/v1/chat/completions", "m3"),
    ]


def test_single_endpoint_group_reaches_every_model_group():
    candidates = _build(
        ["[https://a/v1,https://b/v1]"], ["k"], ["m1,m2"]
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://a/v1/chat/completions", "m2"),
        ("https://b/v1/chat/completions", "m2"),
    ]


def test_single_model_group_reaches_every_endpoint_group():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k"], ["[m1,m2]"]
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://a/v1/chat/completions", "m2"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m2"),
    ]


def test_ungrouped_single_endpoint_keeps_model_count_error():
    with pytest.raises(ValueError, match="once per --llm-endpoint"):
        _build(["https://a/v1"], ["k"], ["m1", "m2"])


def test_group_counts_must_match():
    with pytest.raises(ValueError, match="group"):
        _build(
            ["[https://a/v1,https://b/v1],https://c/v1"], ["k"],
            ["[m1,m2],[m3,m4],[m5,m6]"],
        )


def test_keys_follow_flat_endpoint_order():
    candidates = _build(
        ["[https://a/v1,https://b/v1],https://c/v1"], ["k1", "k2", "k3"],
        ["m1,m2"],
    )

    assert [(c.endpoint, c.api_key) for c in candidates] == [
        ("https://a/v1/chat/completions", "k1"),
        ("https://b/v1/chat/completions", "k2"),
        ("https://c/v1/chat/completions", "k3"),
    ]


def test_all_models_ignores_grouping():
    candidates = _build(
        ["[https://a/v1,https://b/v1]"], ["k"], ["[m1,m2]"], all_models=True
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://a/v1/chat/completions", "m2"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m2"),
    ]


def test_model_effort_overrides_default():
    candidates = _build(
        ["https://a/v1"], ["k"],
        ['[{"model": "m1", "effort": "low"}, "m2"]'],
        effort="high",
    )

    assert [c.effort for c in candidates] == ["low", "high"]


def test_model_effort_can_opt_out_of_default():
    candidates = _build(
        ["https://a/v1"], ["k"], ['{"model": "m1", "effort": ""}'], effort="high"
    )

    assert candidates[0].effort is None


def test_model_priority_keeps_endpoint_then_model():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k"], ["m1", "m2"], all_models=True
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://a/v1/chat/completions", "m2"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m2"),
    ]


def test_endpoint_priority_keeps_model_then_endpoint():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k"], ["m1", "m2"], "endpoint",
        all_models=True,
    )

    assert _pairs(candidates) == [
        ("https://a/v1/chat/completions", "m1"),
        ("https://b/v1/chat/completions", "m1"),
        ("https://a/v1/chat/completions", "m2"),
        ("https://b/v1/chat/completions", "m2"),
    ]


def test_single_key_is_reused_for_every_endpoint():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["only"], ["m"]
    )

    assert [c.api_key for c in candidates] == ["only", "only"]


def test_keys_pair_with_endpoints():
    candidates = _build(
        ["https://a/v1", "https://b/v1"], ["k1", "k2"], ["m"]
    )

    assert [c.api_key for c in candidates] == ["k1", "k2"]


def test_key_count_must_match_endpoints():
    with pytest.raises(ValueError, match="once per --llm-endpoint"):
        _build(
            ["https://a/v1", "https://b/v1"], ["k1", "k2", "k3"], ["m"]
        )



def test_parse_naive_datetime_accepts_supported_formats():
    tz = ZoneInfo("Europe/Moscow")
    expected = datetime(2026, 11, 20, 10, 0, tzinfo=tz)

    assert tg.parse_naive_datetime("2026-11-20-10:00", tz) == expected
    assert tg.parse_naive_datetime("2026-11-20 10:00", tz) == expected


def test_parse_naive_datetime_accepts_seconds():
    tz = ZoneInfo("Europe/Moscow")
    expected = datetime(2026, 11, 20, 10, 0, 30, tzinfo=tz)

    assert tg.parse_naive_datetime("2026-11-20-10:00:30", tz) == expected
    assert tg.parse_naive_datetime("2026-11-20 10:00:30", tz) == expected


def test_parse_naive_datetime_rejects_unknown_format():
    with pytest.raises(ValueError, match="Invalid datetime"):
        tg.parse_naive_datetime("20-11-2026", ZoneInfo("Europe/Moscow"))


def test_resolve_time_range_converts_both_bounds_to_utc():
    tz = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    start, end = tg.resolve_time_range(
        _range_args("2026-11-20-10:00", "2026-11-20-11:00"), now, tz
    )

    assert start == datetime(2026, 11, 20, 7, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)


def test_resolve_time_range_start_only_uses_now_as_end():
    tz = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    start, end = tg.resolve_time_range(_range_args(start="2026-11-20-10:00"), now, tz)

    assert start == datetime(2026, 11, 20, 7, 0, tzinfo=timezone.utc)
    assert end == now


def test_resolve_time_range_end_only_uses_default_window():
    tz = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    start, end = tg.resolve_time_range(_range_args(end="2026-11-20-11:00"), now, tz)

    assert end == datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)
    assert start == end - timedelta(hours=12)


def test_resolve_time_range_offsets_apply_to_missing_start():
    tz = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    start, end = tg.resolve_time_range(
        _range_args(end="2026-11-20-11:00", hours=3), now, tz
    )

    assert end == datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)
    assert start == end - timedelta(hours=3)


def test_resolve_time_range_defaults_to_last_12_hours():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    start, end = tg.resolve_time_range(_range_args(), now, tz)

    assert end == now
    assert start == now - timedelta(hours=12)


def test_resolve_time_range_rejects_reversed_bounds():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    with pytest.raises(ValueError, match="Start time must be before end time"):
        tg.resolve_time_range(
            _range_args("2026-11-21-10:00", "2026-11-20-10:00"), now, tz
        )


def test_chat_reference_strips_negative_100_prefix():
    assert tg.chat_reference("-1001234567890") == tg.PeerChannel(1234567890)


def test_chat_reference_keeps_other_numeric_ids():
    assert tg.chat_reference("1001234567") == tg.PeerChannel(1001234567)


def test_chat_reference_passes_usernames_and_links():
    assert tg.chat_reference("@channel") == "@channel"
    assert tg.chat_reference("https://t.me/channel") == "https://t.me/channel"


def test_fetch_channel_history_stops_at_end_and_skips_empty_text():
    start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    end = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)

    class FakeMessage:
        def __init__(self, date, text):
            self.date = date
            self.text = text

    kept = FakeMessage(datetime(2024, 1, 1, 6, 0, tzinfo=timezone.utc), "keep")
    empty = FakeMessage(datetime(2024, 1, 1, 7, 0, tzinfo=timezone.utc), "")
    after = FakeMessage(datetime(2024, 1, 1, 13, 0, tzinfo=timezone.utc), "late")

    class FakeClient:
        def __init__(self):
            self.calls = []

        async def iter_messages(self, chat_ref, reverse=False, offset_date=None):
            self.calls.append((chat_ref, reverse, offset_date))
            for message in (kept, empty, after):
                yield message

    client = FakeClient()
    result = asyncio.run(
        tg.fetch_channel_history(
            client, "-1001234567890", start, end, tg.MEDIA_ALL
        )
    )

    assert result == [kept]
    assert client.calls == [(tg.PeerChannel(1234567890), True, start)]


def test_fetch_channel_history_passes_username_through():
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, tzinfo=timezone.utc)

    class FakeMessage:
        def __init__(self, date, text):
            self.date = date
            self.text = text

    kept = FakeMessage(datetime(2024, 1, 1, 6, 0, tzinfo=timezone.utc), "hi")

    class FakeClient:
        def __init__(self):
            self.calls = []

        async def iter_messages(self, chat_ref, reverse=False, offset_date=None):
            self.calls.append((chat_ref, reverse, offset_date))
            yield kept

    client = FakeClient()
    result = asyncio.run(
        tg.fetch_channel_history(client, "@channel", start, end, tg.MEDIA_ALL)
    )

    assert result == [kept]
    assert client.calls == [("@channel", True, start)]


@pytest.mark.parametrize(
    ("media", "expected"),
    [
        (None, None),
        (_media(tg.types.MessageMediaEmpty), None),
        (_media(tg.types.MessageMediaWebPage), None),
        (_media(tg.types.MessageMediaPhoto), "[photo]"),
        (
            _media(
                tg.types.MessageMediaPoll,
                poll=SimpleNamespace(question="Best?"),
            ),
            "[poll: Best?]",
        ),
        (_media(tg.types.MessageMediaGeo), "[location]"),
        (_media(tg.types.MessageMediaGeoLive), "[location]"),
        (_media(tg.types.MessageMediaVenue, title="Cafe"), "[venue: Cafe]"),
        (
            _media(
                tg.types.MessageMediaContact,
                first_name="John",
                last_name="Doe",
            ),
            "[contact: John Doe]",
        ),
        (_media(tg.types.MessageMediaDice, emoticon="🎲"), "[dice: 🎲]"),
        (
            _media(
                tg.types.MessageMediaGame,
                game=SimpleNamespace(title="Chess"),
            ),
            "[game: Chess]",
        ),
        (_media(tg.types.MessageMediaInvoice, title="Order"), "[invoice: Order]"),
        (_media(tg.types.MessageMediaStory), "[story]"),
        (_media(tg.types.MessageMediaUnsupported), "[media]"),
    ],
)
def test_media_label_describes_non_document_media(media, expected):
    assert tg.media_label(_message(media=media), tg.MEDIA_ALL) == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (_document_message(), "[document]"),
        (
            _document_message(
                _attribute(tg.types.DocumentAttributeFilename, file_name="report.pdf")
            ),
            "[document: report.pdf]",
        ),
        (_document_message(_attribute(tg.types.DocumentAttributeSticker)), "[sticker]"),
        (_document_message(_attribute(tg.types.DocumentAttributeAnimated)), "[gif]"),
        (
            _document_message(
                _attribute(tg.types.DocumentAttributeVideo, round_message=False)
            ),
            "[video]",
        ),
        (
            _document_message(
                _attribute(tg.types.DocumentAttributeVideo, round_message=True)
            ),
            "[video note]",
        ),
        (
            _document_message(_attribute(tg.types.DocumentAttributeAudio, voice=False)),
            "[audio]",
        ),
        (
            _document_message(_attribute(tg.types.DocumentAttributeAudio, voice=True)),
            "[voice]",
        ),
    ],
)
def test_media_label_describes_document_media(message, expected):
    assert tg.media_label(message, tg.MEDIA_ALL) == expected


def test_fetch_channel_history_keeps_media_only_messages():
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, tzinfo=timezone.utc)
    photo = _message(
        media=_media(tg.types.MessageMediaPhoto),
        date=datetime(2024, 1, 1, 6, tzinfo=timezone.utc),
    )
    poll = _message(
        media=_media(
            tg.types.MessageMediaPoll,
            poll=SimpleNamespace(question="Q"),
        ),
        date=datetime(2024, 1, 1, 7, tzinfo=timezone.utc),
    )
    empty = _message(date=datetime(2024, 1, 1, 8, tzinfo=timezone.utc))
    late = _message(
        text="late",
        date=datetime(2024, 1, 3, tzinfo=timezone.utc),
    )

    class FakeClient:
        async def iter_messages(self, chat_ref, reverse=False, offset_date=None):
            for message in (photo, poll, empty, late):
                yield message

    result = asyncio.run(
        tg.fetch_channel_history(FakeClient(), "@c", start, end, tg.MEDIA_ALL)
    )

    assert result == [photo, poll]


def test_print_message_marks_media_with_caption(capsys):
    tg.print_message(
        _message(text="caption", media=_media(tg.types.MessageMediaPhoto)),
        ZoneInfo("UTC"),
        frame=False,
        enabled=tg.MEDIA_ALL,
    )

    assert capsys.readouterr().out == "  [2026-11-27 12:00:00] [photo] caption\n"


def test_print_message_marks_media_without_caption(capsys):
    tg.print_message(
        _message(media=_media(tg.types.MessageMediaPhoto)),
        ZoneInfo("UTC"),
        frame=False,
        enabled=tg.MEDIA_ALL,
    )

    assert capsys.readouterr().out == "  [2026-11-27 12:00:00] [photo]\n"


def test_print_message_omits_disabled_media(capsys):
    tg.print_message(
        _message(text="caption", media=_media(tg.types.MessageMediaPhoto)),
        ZoneInfo("UTC"),
        frame=False,
        enabled=frozenset(),
    )

    assert capsys.readouterr().out == "  [2026-11-27 12:00:00] caption\n"


def test_media_label_honours_enabled_types():
    message = _message(media=_media(tg.types.MessageMediaPhoto))

    assert tg.media_label(message, frozenset()) is None
    assert tg.media_label(message, frozenset({"video"})) is None
    assert tg.media_label(message, frozenset({"photo"})) == "[photo]"


def test_fetch_channel_history_filters_media_by_type():
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, tzinfo=timezone.utc)
    photo = _message(
        media=_media(tg.types.MessageMediaPhoto),
        date=datetime(2024, 1, 1, 6, tzinfo=timezone.utc),
    )
    poll = _message(
        media=_media(
            tg.types.MessageMediaPoll,
            poll=SimpleNamespace(question="Q"),
        ),
        date=datetime(2024, 1, 1, 7, tzinfo=timezone.utc),
    )

    class FakeClient:
        async def iter_messages(self, chat_ref, reverse=False, offset_date=None):
            for message in (photo, poll):
                yield message

    result = asyncio.run(
        tg.fetch_channel_history(
            FakeClient(), "@c", start, end, frozenset({"photo"})
        )
    )

    assert result == [photo]
    assert asyncio.run(
        tg.fetch_channel_history(FakeClient(), "@c", start, end, frozenset())
    ) == []


def test_parse_media_modes():
    assert tg.parse_media([]) == frozenset()
    assert tg.parse_media(["no"]) == frozenset()
    assert tg.parse_media(["yes"]) == tg.MEDIA_ALL
    assert tg.parse_media(["photo"]) == frozenset({"photo"})
    assert tg.parse_media(["photo,video"]) == frozenset({"photo", "video"})
    assert tg.parse_media(["PHOTO", " video "]) == frozenset({"photo", "video"})
    assert tg.parse_media(["geo"]) == frozenset({"location"})


@pytest.mark.parametrize(
    "values",
    [
        ["bogus"],
        ["yes", "photo"],
        ["no", "photo"],
    ],
)
def test_parse_media_rejects_invalid_values(values):
    with pytest.raises(ValueError):
        tg.parse_media(values)


def test_parser_media_defaults_to_no(monkeypatch):
    monkeypatch.delenv("TELEGRAM_GET_MEDIA", raising=False)

    assert tg.build_parser().parse_args([]).media == []


def test_parser_reads_media_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_MEDIA", "photo,video")

    assert tg.build_parser().parse_args([]).media == ["photo", "video"]


def test_parser_media_cli_extends_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_MEDIA", "photo")

    args = tg.build_parser().parse_args(["--media", "video"])

    assert args.media == ["photo", "video"]


def test_main_rejects_unknown_media(monkeypatch, capsys):
    code = _run_main(monkeypatch, ["--media", "bogus"])

    assert code == 2
    assert "unknown --media value" in capsys.readouterr().err


def test_main_help_lists_media_option(monkeypatch, capsys):
    code = _run_main(monkeypatch, ["--help"])

    assert code == 0
    output = capsys.readouterr().out
    assert "--media" in output
    assert "TELEGRAM_GET_MEDIA" in output


def test_query_llm_posts_openai_payload(llm):
    llm.route("ok", lambda attempt, request: _answer("ANSWER"))

    answer = tg.query_llm(_endpoint(llm, "ok"), "KEY", "MODEL", "PROMPT", "CONTENT", 5)

    assert answer == "ANSWER"
    assert llm.requests == [
        {
            "path": "/ok/chat/completions",
            "auth": "Bearer KEY",
            "body": {
                "model": "MODEL",
                "messages": [
                    {"role": "system", "content": "PROMPT"},
                    {"role": "user", "content": "CONTENT"},
                ],
            },
        }
    ]


def test_query_llm_sends_reasoning_effort(llm):
    llm.route("effort", lambda attempt, request: _answer("ANSWER"))

    tg.query_llm(
        _endpoint(llm, "effort"), "KEY", "MODEL", "PROMPT", "CONTENT", 5, "high"
    )

    assert llm.requests[0]["body"]["reasoning_effort"] == "high"


def test_query_llm_omits_empty_reasoning_effort(llm):
    llm.route("none", lambda attempt, request: _answer("ANSWER"))

    tg.query_llm(_endpoint(llm, "none"), "KEY", "MODEL", "PROMPT", "CONTENT", 5, "")

    assert "reasoning_effort" not in llm.requests[0]["body"]


def test_query_fallback_forwards_model_effort(llm, capsys):
    llm.route("ok", lambda attempt, request: _answer("A"))
    candidates = [tg.Candidate(_endpoint(llm, "ok"), "K", "M", "low")]

    tg.query_fallback(candidates, "P", "C", 5, 0, 1)

    assert llm.requests[0]["body"]["reasoning_effort"] == "low"


@pytest.mark.parametrize(
    ("model", "extra", "expected"),
    [
        ('{"model": "m1", "effort": "high"}', [], "high"),
        ('{"model": "m1", "effort": ""}', ["--llm-effort", "high"], None),
        ("m1", ["--llm-effort", "low"], "low"),
    ],
)
def test_main_puts_effort_in_request_payload(
    monkeypatch, capsys, llm, model, extra, expected
):
    llm.route("answer", lambda attempt, request: _answer("SUMMARY"))

    async def fake_async(args, tz, start, end):
        print("FETCHED")

    monkeypatch.setattr(tg, "async_main", fake_async)
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a", "--llm-prompt", "P",
            "--llm-endpoint", llm.url("answer"),
            "--llm-model", model,
            "--llm-api-key", "k",
            *extra,
        ],
    )

    tg.main()

    body = llm.requests[0]["body"]
    if expected is None:
        assert "reasoning_effort" not in body
    else:
        assert body["reasoning_effort"] == expected


@pytest.mark.parametrize("content", [None, "", "  \n\t "])
def test_query_llm_rejects_empty_content(llm, content):
    llm.route(
        "empty",
        lambda attempt, request: (200, {"choices": [{"message": {"content": content}}]}),
    )

    with pytest.raises(tg.LLMError, match="empty response") as exc_info:
        tg.query_llm(_endpoint(llm, "empty"), "K", "M", "P", "C", 5)

    assert exc_info.value.retryable is True
    assert llm.count("empty") == 1


def test_query_llm_marks_429_rate_limit_retryable(llm):
    llm.route("limited", lambda attempt, request: (429, b"limit"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_llm(_endpoint(llm, "limited"), "K", "M", "P", "C", 5)

    assert exc_info.value.rate_limited is True
    assert exc_info.value.retryable is True
    assert "HTTP 429" in str(exc_info.value)


def test_query_llm_payment_required_is_not_retryable(llm):
    llm.route("paid", lambda attempt, request: (402, b"payment required"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_llm(_endpoint(llm, "paid"), "K", "M", "P", "C", 5)

    assert exc_info.value.rate_limited is False
    assert exc_info.value.retryable is False
    assert "HTTP 402" in str(exc_info.value)


def test_query_llm_server_error_is_not_retryable(llm):
    llm.route("broken", lambda attempt, request: (500, b"boom"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_llm(_endpoint(llm, "broken"), "K", "M", "P", "C", 5)

    assert exc_info.value.rate_limited is False
    assert exc_info.value.retryable is False
    assert "HTTP 500" in str(exc_info.value)
    assert "boom" in str(exc_info.value)


def test_query_llm_rejects_invalid_json(llm):
    llm.route("garbage", lambda attempt, request: (200, b"not json"))

    with pytest.raises(tg.LLMError, match="not valid JSON") as exc_info:
        tg.query_llm(_endpoint(llm, "garbage"), "K", "M", "P", "C", 5)

    assert exc_info.value.retryable is False


def test_query_llm_rejects_unexpected_structure(llm):
    llm.route("weird", lambda attempt, request: (200, {"nope": True}))

    with pytest.raises(tg.LLMError, match="Unexpected LLM response"):
        tg.query_llm(_endpoint(llm, "weird"), "K", "M", "P", "C", 5)


def test_query_llm_timeout_is_retryable(llm):
    def slow(attempt, request):
        time.sleep(1.0)
        return _answer("LATE")

    llm.route("slow", slow)

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_llm(_endpoint(llm, "slow"), "K", "M", "P", "C", 0.2)

    assert exc_info.value.rate_limited is False
    assert exc_info.value.retryable is True


def test_query_fallback_first_candidate_wins(llm):
    llm.route("one", lambda attempt, request: _answer("ONE"))

    answer = tg.query_fallback(
        _candidates((_endpoint(llm, "one"), "K", "m")), "P", "C", 5, None, 0.01
    )

    assert answer == "ONE"
    assert llm.count("one") == 1


def test_query_fallback_switches_on_server_error(llm):
    llm.route("bad", lambda attempt, request: (500, b"boom"))
    llm.route("good", lambda attempt, request: _answer("GOOD"))

    answer = tg.query_fallback(
        _candidates(
            (_endpoint(llm, "bad"), "K", "m1"),
            (_endpoint(llm, "good"), "K", "m2"),
        ),
        "P",
        "C",
        5,
        None,
        0.01,
    )

    assert answer == "GOOD"
    assert llm.count("bad") == 1
    assert llm.count("good") == 1


def test_query_fallback_switches_on_empty_response(llm):
    llm.route("empty", lambda attempt, request: _answer(""))
    llm.route("good", lambda attempt, request: _answer("GOOD"))

    answer = tg.query_fallback(
        _candidates(
            (_endpoint(llm, "empty"), "K", "m1"),
            (_endpoint(llm, "good"), "K", "m2"),
        ),
        "P",
        "C",
        5,
        None,
        0.01,
    )

    assert answer == "GOOD"
    assert llm.count("empty") == 1
    assert llm.count("good") == 1


def test_query_fallback_raises_when_every_candidate_is_empty(llm):
    llm.route("empty1", lambda attempt, request: _answer(""))
    llm.route("empty2", lambda attempt, request: _answer("   "))

    with pytest.raises(tg.LLMError, match="empty response"):
        tg.query_fallback(
            _candidates(
                (_endpoint(llm, "empty1"), "K", "m1"),
                (_endpoint(llm, "empty2"), "K", "m2"),
            ),
            "P",
            "C",
            5,
            0,
            0.01,
        )

    assert llm.count("empty1") == 1
    assert llm.count("empty2") == 1


def test_query_fallback_switches_on_rate_limit_when_alternative_exists(llm):
    llm.route("limited", lambda attempt, request: (429, b"limit"))
    llm.route("good", lambda attempt, request: _answer("GOOD"))

    answer = tg.query_fallback(
        _candidates(
            (_endpoint(llm, "limited"), "K", "m1"),
            (_endpoint(llm, "good"), "K", "m2"),
        ),
        "P",
        "C",
        5,
        None,
        0.01,
    )

    assert answer == "GOOD"
    assert llm.count("limited") == 1
    assert llm.count("good") == 1


def test_query_fallback_retries_last_candidate_on_rate_limit(llm):
    llm.route(
        "limited",
        lambda attempt, request: (429, b"limit") if attempt == 1 else _answer("LATE"),
    )

    answer = tg.query_fallback(
        _candidates((_endpoint(llm, "limited"), "K", "m")), "P", "C", 5, 1, 0.01
    )

    assert answer == "LATE"
    assert llm.count("limited") == 2


def test_query_fallback_rate_limit_retries_can_be_disabled(llm):
    llm.route("limited", lambda attempt, request: (429, b"limit"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_fallback(
            _candidates((_endpoint(llm, "limited"), "K", "m")), "P", "C", 5, 0, 0.01
        )

    assert exc_info.value.rate_limited is True
    assert llm.count("limited") == 1


def test_query_fallback_default_retries_are_bounded(llm, monkeypatch):
    monkeypatch.setattr(tg.time, "sleep", lambda _seconds: None)
    llm.route("limited", lambda attempt, request: (429, b"limit"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_fallback(
            _candidates((_endpoint(llm, "limited"), "K", "m")), "P", "C", 5, None, 0.01
        )

    assert exc_info.value.rate_limited is True
    assert llm.count("limited") == tg.DEFAULT_LLM_RETRIES + 1


def test_query_fallback_does_not_retry_402(llm, monkeypatch):
    monkeypatch.setattr(tg.time, "sleep", lambda _seconds: None)
    llm.route("paid", lambda attempt, request: (402, b"payment required"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_fallback(
            _candidates((_endpoint(llm, "paid"), "K", "m")), "P", "C", 5, None, 0.01
        )

    assert exc_info.value.retryable is False
    assert llm.count("paid") == 1


def test_query_fallback_does_not_retry_server_errors(llm):
    llm.route("bad", lambda attempt, request: (500, b"boom"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_fallback(
            _candidates((_endpoint(llm, "bad"), "K", "m")), "P", "C", 5, 3, 0.01
        )

    assert exc_info.value.retryable is False
    assert llm.count("bad") == 1


def test_query_fallback_retries_timeout_on_last_candidate(llm):
    def slow_first(attempt, request):
        if attempt == 1:
            time.sleep(1.0)
        return _answer("LATE")

    llm.route("slow", slow_first)

    answer = tg.query_fallback(
        _candidates((_endpoint(llm, "slow"), "K", "m")), "P", "C", 0.2, 1, 0.01
    )

    assert answer == "LATE"
    assert llm.count("slow") == 2


def test_query_parallel_first_success_wins(llm):
    def slow(attempt, request):
        time.sleep(0.5)
        return _answer("SLOW")

    llm.route("slow", slow)
    llm.route("fast", lambda attempt, request: _answer("FAST"))

    answer = tg.query_parallel(
        _candidates(
            (_endpoint(llm, "slow"), "K", "m1"),
            (_endpoint(llm, "fast"), "K", "m2"),
        ),
        "P",
        "C",
        5,
        None,
        0.01,
    )

    assert answer == "FAST"
    assert llm.count("slow") == 1
    assert llm.count("fast") == 1


def test_query_parallel_skips_empty_response(llm):
    llm.route("empty", lambda attempt, request: _answer(""))
    llm.route("good", lambda attempt, request: _answer("GOOD"))

    answer = tg.query_parallel(
        _candidates(
            (_endpoint(llm, "empty"), "K", "m1"),
            (_endpoint(llm, "good"), "K", "m2"),
        ),
        "P",
        "C",
        5,
        0,
        0.01,
    )

    assert answer == "GOOD"


def test_query_parallel_aggregates_all_failures(llm):
    llm.route("bad1", lambda attempt, request: (500, b"one"))
    llm.route("bad2", lambda attempt, request: (500, b"two"))

    with pytest.raises(tg.LLMError) as exc_info:
        tg.query_parallel(
            _candidates(
                (_endpoint(llm, "bad1"), "K", "m1"),
                (_endpoint(llm, "bad2"), "K", "m2"),
            ),
            "P",
            "C",
            5,
            0,
            0.01,
        )

    assert "one" in str(exc_info.value)
    assert "two" in str(exc_info.value)


def test_query_parallel_retries_rate_limited_batch(llm):
    # query_parallel_once returns on the first success, so both endpoints must
    # have their retry counted before either answers; otherwise the assertion
    # races the winning thread's early return.
    barrier = threading.Barrier(2)

    def rate_limited_then_ok(attempt, request):
        if attempt == 1:
            return 429, b"limit"
        barrier.wait(timeout=5)
        return _answer("OK")

    llm.route("p1", rate_limited_then_ok)
    llm.route("p2", rate_limited_then_ok)

    answer = tg.query_parallel(
        _candidates(
            (_endpoint(llm, "p1"), "K", "m1"),
            (_endpoint(llm, "p2"), "K", "m2"),
        ),
        "P",
        "C",
        5,
        1,
        0.01,
    )

    assert answer == "OK"
    assert llm.count("p1") == 2
    assert llm.count("p2") == 2


def test_parser_reads_secret_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_API_HASH", "ENVHASH")
    monkeypatch.setenv("TELEGRAM_GET_SESSION_STRING", "ENVSESSION")

    args = tg.build_parser().parse_args(["--api-id", "1"])

    assert args.api_hash == "ENVHASH"
    assert args.session_string == "ENVSESSION"


def test_cli_overrides_secret_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_API_HASH", "ENVHASH")
    monkeypatch.setenv("TELEGRAM_GET_SESSION_STRING", "ENVSESSION")

    args = tg.build_parser().parse_args(
        ["--api-id", "1", "--api-hash", "CLI", "--session-string", "CLISESSION"]
    )

    assert args.api_hash == "CLI"
    assert args.session_string == "CLISESSION"


def test_parser_reads_option_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_API_ID", "123")
    monkeypatch.setenv("TELEGRAM_GET_CHAT", "@a, @b")
    monkeypatch.setenv("TELEGRAM_GET_TZ", "Europe/Moscow")
    monkeypatch.setenv("TELEGRAM_GET_HUMAN", "1")
    monkeypatch.setenv("TELEGRAM_GET_FRAME", "no")
    monkeypatch.setenv("TELEGRAM_GET_OFFSET_DAYS", "3")
    monkeypatch.setenv("TELEGRAM_GET_START", "2026-11-20-10:00")
    monkeypatch.setenv("TELEGRAM_GET_LLM_ENDPOINT", "https://a/v1,https://b/v1")
    monkeypatch.setenv("TELEGRAM_GET_LLM_MODEL", "m1,m2")
    monkeypatch.setenv("TELEGRAM_GET_LLM_EFFORT", "medium")
    monkeypatch.setenv("TELEGRAM_GET_LLM_PROMPT", "Summarise")
    monkeypatch.setenv("TELEGRAM_GET_LLM_MODE", "parallel")
    monkeypatch.setenv("TELEGRAM_GET_LLM_ALL_MODELS", "1")
    monkeypatch.setenv("TELEGRAM_GET_LLM_RETRIES", "2")
    monkeypatch.setenv("TELEGRAM_GET_LLM_TIMEOUT", "7")
    monkeypatch.setenv("TELEGRAM_GET_BOT_URL", "http://bot/publish")

    args = tg.build_parser().parse_args([])

    assert args.api_id == 123
    assert args.chat == ["@a", "@b"]
    assert args.tz == "Europe/Moscow"
    assert args.human is True
    assert args.frame is False
    assert args.offset_days == 3.0
    assert args.start == "2026-11-20-10:00"
    assert args.llm_endpoint == ["https://a/v1", "https://b/v1"]
    assert args.llm_model == ["m1", "m2"]
    assert args.llm_effort == "medium"
    assert args.llm_prompt == "Summarise"
    assert args.llm_mode == "parallel"
    assert args.llm_all_models is True
    assert args.llm_retries == 2
    assert args.llm_timeout == 7.0
    assert args.bot_url == "http://bot/publish"


def test_parser_reads_grouped_llm_env(monkeypatch):
    monkeypatch.setenv(
        "TELEGRAM_GET_LLM_ENDPOINT", "[https://a/v1,https://b/v1],https://c/v1"
    )
    monkeypatch.setenv(
        "TELEGRAM_GET_LLM_MODEL", '[{"model": "m1", "effort": "high"}],m2'
    )

    args = tg.build_parser().parse_args([])

    assert args.llm_endpoint == ["[https://a/v1,https://b/v1]", "https://c/v1"]
    assert args.llm_model == ['[{"model": "m1", "effort": "high"}]', "m2"]


def test_cli_overrides_option_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_TZ", "UTC")
    monkeypatch.setenv("TELEGRAM_GET_LLM_MODE", "parallel")

    args = tg.build_parser().parse_args(["--tz", "Europe/Moscow", "--llm-mode", "fallback"])

    assert args.tz == "Europe/Moscow"
    assert args.llm_mode == "fallback"


def test_option_env_appends_to_chat(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GET_CHAT", "@a")

    args = tg.build_parser().parse_args(["--chat", "@b"])

    assert args.chat == ["@a", "@b"]


def test_help_does_not_leak_env_values(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_GET_API_HASH", "SECRET_HASH")
    monkeypatch.setenv("TELEGRAM_GET_SESSION_STRING", "SECRET_SESSION")
    monkeypatch.setenv("TELEGRAM_GET_LLM_KEY", "SECRET_KEY")
    monkeypatch.setenv("TELEGRAM_GET_API_ID", "424242")
    monkeypatch.setenv("TELEGRAM_GET_CHAT", "@secret_chat")
    monkeypatch.setenv("TELEGRAM_GET_LLM_PROMPT", "SECRET_PROMPT")
    monkeypatch.setenv("TELEGRAM_GET_BOT_URL", "http://secret/publish")
    _set_argv(monkeypatch, ["--help"])

    with pytest.raises(SystemExit):
        tg.build_parser().parse_args()

    output = capsys.readouterr().out
    assert "SECRET_HASH" not in output
    assert "SECRET_SESSION" not in output
    assert "SECRET_KEY" not in output
    assert "424242" not in output
    assert "secret_chat" not in output
    assert "SECRET_PROMPT" not in output
    assert "http://secret/publish" not in output


def test_main_requires_api_id(monkeypatch, capsys):
    assert _run_main(monkeypatch, []) == 2
    assert "TELEGRAM_GET_API_ID" in capsys.readouterr().err


def test_main_requires_api_hash(monkeypatch, capsys):
    assert _run_main(monkeypatch, ["--api-id", "1"]) == 2
    assert "TELEGRAM_GET_API_HASH" in capsys.readouterr().err


def test_main_requires_session(monkeypatch, capsys):
    assert _run_main(monkeypatch, ["--api-id", "1", "--api-hash", "h"]) == 2
    assert "TELEGRAM_GET_SESSION_STRING" in capsys.readouterr().err


def test_main_requires_llm_endpoint_model_and_prompt(monkeypatch, capsys):
    assert _run_main(monkeypatch, ["--api-id", "1", "--llm-model", "m"]) == 2
    assert "--llm-endpoint" in capsys.readouterr().err


def test_main_rejects_non_socks_proxy(monkeypatch, capsys):
    code = _run_main(
        monkeypatch,
        ["--api-id", "1", "--socks-proxy", "http://127.0.0.1:1080"],
    )
    assert code == 2
    assert "socks5" in capsys.readouterr().err


def test_main_rejects_llm_with_generate_session(monkeypatch, capsys):
    code = _run_main(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--generate-session",
            "--llm-endpoint",
            "http://a",
            "--llm-model",
            "m",
            "--llm-prompt",
            "p",
            "--llm-api-key",
            "k",
        ],
    )

    assert code == 2
    assert "cannot be used with --generate-session" in capsys.readouterr().err


def test_main_rejects_key_count_mismatch(monkeypatch, capsys):
    code = _run_main(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--llm-endpoint",
            "http://a",
            "--llm-endpoint",
            "http://b",
            "--llm-model",
            "m",
            "--llm-prompt",
            "p",
            "--llm-api-key",
            "k1",
            "--llm-api-key",
            "k2",
            "--llm-api-key",
            "k3",
        ],
    )

    assert code == 2
    assert "once per --llm-endpoint" in capsys.readouterr().err


def test_main_requires_llm_key(monkeypatch, capsys):
    code = _run_main(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--llm-endpoint",
            "http://a",
            "--llm-model",
            "m",
            "--llm-prompt",
            "p",
        ],
    )

    assert code == 2
    assert "TELEGRAM_GET_LLM_KEY" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        (("--llm-retries", "-1"), "--llm-retries"),
        (("--llm-retry-delay", "-1"), "--llm-retry-delay"),
        (("--llm-timeout", "0"), "--llm-timeout"),
    ],
)
def test_main_validates_llm_numbers(monkeypatch, capsys, extra, needle):
    argv = [
        "--api-id",
        "1",
        "--llm-endpoint",
        "http://a",
        "--llm-model",
        "m",
        "--llm-prompt",
        "p",
        "--llm-api-key",
        "k",
        *extra,
    ]

    assert _run_main(monkeypatch, argv) == 2
    assert needle in capsys.readouterr().err


def test_main_help_lists_llm_options(monkeypatch, capsys):
    assert _run_main(monkeypatch, ["--help"]) == 0
    output = capsys.readouterr().out

    for flag in (
        "--llm-endpoint",
        "--llm-api-key",
        "--llm-model",
        "--llm-effort",
        "--llm-prompt",
        "--llm-mode",
        "--llm-priority",
        "--llm-retries",
        "--llm-retry-delay",
        "--llm-timeout",
    ):
        assert flag in output


@pytest.fixture
def wiring(monkeypatch):
    calls = {}

    async def fake_async(args, tz, start, end):
        calls["chat"] = list(args.chat or [])
        calls["media"] = args.media
        print("FETCHED")

    def fake_fallback(candidates, prompt, content, timeout, retries, delay):
        calls.update(
            mode="fallback",
            candidates=list(candidates),
            prompt=prompt,
            content=content,
            timeout=timeout,
            retries=retries,
            delay=delay,
        )
        return "ANSWER"

    def fake_parallel(candidates, prompt, content, timeout, retries, delay):
        calls.update(
            mode="parallel",
            candidates=list(candidates),
            prompt=prompt,
            content=content,
            timeout=timeout,
            retries=retries,
            delay=delay,
        )
        return "PARALLEL"

    monkeypatch.setattr(tg, "async_main", fake_async)
    monkeypatch.setattr(tg, "query_fallback", fake_fallback)
    monkeypatch.setattr(tg, "query_parallel", fake_parallel)
    return calls


def test_main_parses_media_selection(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a", "--media", "photo",
        ],
    )

    tg.main()

    assert wiring["media"] == frozenset({"photo"})


def test_main_defaults_media_to_no(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a",
        ],
    )

    tg.main()

    assert wiring["media"] == frozenset()


def test_main_fallback_uses_env_key_and_captured_output(monkeypatch, capsys, wiring):
    monkeypatch.setenv("TELEGRAM_GET_LLM_KEY", "ENVKEY")
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-endpoint",
            "http://b/v1",
            "--llm-model",
            "m",
        ],
    )

    tg.main()

    assert capsys.readouterr().out == "ANSWER\n"
    assert wiring["mode"] == "fallback"
    assert wiring["content"] == "FETCHED\n"
    assert [c.endpoint for c in wiring["candidates"]] == [
        "http://a/v1/chat/completions",
        "http://b/v1/chat/completions",
    ]
    assert [c.api_key for c in wiring["candidates"]] == ["ENVKEY", "ENVKEY"]
    assert wiring["timeout"] == 120.0
    assert wiring["retries"] is None
    assert wiring["delay"] == 5.0


def test_main_env_llm_keys_pair_with_endpoints(monkeypatch, capsys, wiring):
    monkeypatch.setenv("TELEGRAM_GET_LLM_KEY", "k1,k2")
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a",
            "--llm-prompt", "P",
            "--llm-endpoint", "http://a/v1",
            "--llm-endpoint", "http://b/v1",
            "--llm-model", "m",
        ],
    )

    tg.main()

    assert [c.api_key for c in wiring["candidates"]] == ["k1", "k2"]


def test_main_cli_llm_key_extends_env_key(monkeypatch, capsys, wiring):
    monkeypatch.setenv("TELEGRAM_GET_LLM_KEY", "k1")
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a",
            "--llm-prompt", "P",
            "--llm-endpoint", "http://a/v1",
            "--llm-endpoint", "http://b/v1",
            "--llm-model", "m",
            "--llm-api-key", "k2",
        ],
    )

    tg.main()

    assert [c.api_key for c in wiring["candidates"]] == ["k1", "k2"]


def test_main_reads_prompt_from_file(monkeypatch, capsys, wiring, tmp_path):
    monkeypatch.setenv("TELEGRAM_GET_LLM_KEY", "K")
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("line one\nline two\n", encoding="utf-8")
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a",
            "--llm-prompt-file", str(prompt_file),
            "--llm-endpoint", "http://a/v1", "--llm-model", "m",
        ],
    )

    tg.main()

    assert wiring["prompt"] == "line one\nline two\n"


def test_main_inline_prompt_wins_over_file(monkeypatch, capsys, wiring, tmp_path):
    monkeypatch.setenv("TELEGRAM_GET_LLM_KEY", "K")
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("FROM FILE", encoding="utf-8")
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a",
            "--llm-prompt", "INLINE",
            "--llm-prompt-file", str(prompt_file),
            "--llm-endpoint", "http://a/v1", "--llm-model", "m",
        ],
    )

    tg.main()

    assert wiring["prompt"] == "INLINE"


def test_main_missing_prompt_file_errors(monkeypatch, capsys, tmp_path):
    code = _run_main(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a",
            "--llm-prompt-file", str(tmp_path / "nope.txt"),
            "--llm-endpoint", "http://a/v1", "--llm-model", "m", "--llm-api-key", "k",
        ],
    )

    assert code == 2
    assert "llm-prompt-file" in capsys.readouterr().err


def test_main_parallel_mode_calls_query_parallel(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-mode",
            "parallel",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-model",
            "m",
            "--llm-api-key",
            "k",
        ],
    )

    tg.main()

    assert capsys.readouterr().out == "PARALLEL\n"
    assert wiring["mode"] == "parallel"


def test_main_forwards_priority_and_retry_options(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-endpoint",
            "http://b/v1",
            "--llm-model",
            "m1",
            "--llm-model",
            "m2",
            "--llm-all-models",
            "--llm-api-key",
            "k",
            "--llm-priority",
            "endpoint",
            "--llm-retries",
            "2",
            "--llm-retry-delay",
            "0.5",
            "--llm-timeout",
            "7",
        ],
    )

    tg.main()

    assert [(c.endpoint, c.model) for c in wiring["candidates"]] == [
        ("http://a/v1/chat/completions", "m1"),
        ("http://b/v1/chat/completions", "m1"),
        ("http://a/v1/chat/completions", "m2"),
        ("http://b/v1/chat/completions", "m2"),
    ]
    assert wiring["retries"] == 2
    assert wiring["delay"] == 0.5
    assert wiring["timeout"] == 7.0


def test_main_pairs_per_endpoint_keys(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-endpoint",
            "http://b/v1",
            "--llm-model",
            "m",
            "--llm-api-key",
            "k1",
            "--llm-api-key",
            "k2",
        ],
    )

    tg.main()

    assert [c.api_key for c in wiring["candidates"]] == ["k1", "k2"]


def test_main_pairs_per_endpoint_models(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-endpoint",
            "http://b/v1",
            "--llm-model",
            "m1",
            "--llm-model",
            "m2",
            "--llm-api-key",
            "k",
        ],
    )

    tg.main()

    assert [(c.endpoint, c.model) for c in wiring["candidates"]] == [
        ("http://a/v1/chat/completions", "m1"),
        ("http://b/v1/chat/completions", "m2"),
    ]


def test_main_pairs_grouped_models(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a", "--llm-prompt", "P",
            "--llm-endpoint", "http://a/v1",
            "--llm-endpoint", "http://b/v1",
            "--llm-model", "[m1,m2],m3",
            "--llm-api-key", "k",
        ],
    )

    tg.main()

    assert [(c.endpoint, c.model) for c in wiring["candidates"]] == [
        ("http://a/v1/chat/completions", "m1"),
        ("http://a/v1/chat/completions", "m2"),
        ("http://b/v1/chat/completions", "m3"),
    ]


def test_main_applies_default_effort(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id", "1", "--api-hash", "h", "--session-string", "s",
            "--chat", "@a", "--llm-prompt", "P",
            "--llm-endpoint", "http://a/v1", "--llm-model", "m1",
            "--llm-effort", "high",
            "--llm-api-key", "k",
        ],
    )

    tg.main()

    assert [c.effort for c in wiring["candidates"]] == ["high"]


def test_main_rejects_invalid_model_object(monkeypatch, capsys):
    code = _run_main(
        monkeypatch,
        [
            "--llm-prompt", "P", "--llm-endpoint", "http://a/v1",
            "--llm-model", "{}", "--llm-api-key", "k",
        ],
    )

    assert code == 2
    assert "model object" in capsys.readouterr().err


def test_main_splits_chat_values(monkeypatch, capsys, wiring):
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a,@b",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-model",
            "m",
            "--llm-api-key",
            "k",
        ],
    )

    tg.main()

    assert wiring["chat"] == ["@a", "@b"]


def test_main_publishes_to_bot_without_stdout(monkeypatch, capsys, wiring):
    published = {}

    def fake_publish(url, text, token):
        published.update(url=url, text=text, token=token)

    monkeypatch.setattr(tg, "publish_to_bot", fake_publish)
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-model",
            "m",
            "--llm-api-key",
            "k",
            "--bot-url",
            "http://bot/publish",
            "--bot-publish-token",
            "tok",
        ],
    )

    tg.main()

    assert capsys.readouterr().out == ""
    assert published == {
        "url": "http://bot/publish",
        "text": "ANSWER",
        "token": "tok",
    }


def test_main_exits_when_bot_publish_fails(monkeypatch, wiring):
    def fail(*args):
        raise OSError("down")

    monkeypatch.setattr(tg, "publish_to_bot", fail)
    code = _run_main(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-model",
            "m",
            "--llm-api-key",
            "k",
            "--bot-url",
            "http://bot/publish",
        ],
    )
    assert code == "Failed to publish to bot: down"


def test_main_llm_error_exits_with_message(monkeypatch, wiring):
    def fail(*args, **kwargs):
        raise tg.LLMError("boom")

    monkeypatch.setattr(tg, "query_fallback", fail)
    _set_argv(
        monkeypatch,
        [
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--session-string",
            "s",
            "--chat",
            "@a",
            "--llm-prompt",
            "P",
            "--llm-endpoint",
            "http://a/v1",
            "--llm-model",
            "m",
            "--llm-api-key",
            "k",
        ],
    )

    with pytest.raises(SystemExit) as exc_info:
        tg.main()

    assert exc_info.value.code == "boom"
