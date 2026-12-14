#!/usr/bin/env python3
"""
 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import argparse
import asyncio
import contextlib
import io
import json
import os
import queue
import shutil
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError
from telethon.tl import types
from telethon.tl.custom import Message
from telethon.tl.types import Channel, PeerChannel

from proxy_support import (
    PROXY_AVAILABLE,
    parse_socks_proxy,
    proxy_opener,
    telethon_proxy,
)


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Return an environment value, treating an empty string as unset."""
    value = os.environ.get(name)
    return value if value else default


def env_list(name: str, sep: str = ",") -> Optional[list[str]]:
    value = os.environ.get(name)
    if not value:
        return None
    return [item.strip() for item in value.split(sep) if item.strip()]


def env_groups(name: str) -> Optional[list[str]]:
    """Like env_list, but keeps [..] groups and JSON objects intact."""
    value = os.environ.get(name)
    if not value:
        return None
    try:
        return split_top_level(value)
    except ValueError:
        # Leave the malformed value intact; main() reports it as a parser error.
        return [value.strip()]


def env_flag(name: str) -> bool:
    value = os.environ.get(name)
    return bool(value) and value.strip().lower() in ("1", "true", "yes", "on")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch messages from Telegram channels for a given time range, "
            "list available channels, or generate a StringSession."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Generate a session string once
  %(prog)s --generate-session --api-id 123 --api-hash abc

  # List channels
  %(prog)s --list-channels --api-id 123 --api-hash abc --session-string "..."

  # Fetch last 12 hours (default)
  %(prog)s --api-id 123 --api-hash abc --session-string "..." --chat @ch

  # Fetch last 3 days
  %(prog)s ... --offset-days 3

  # Fetch an absolute range
  %(prog)s ... --start "2026-11-20-10:00" --end "2026-11-25-18:00" --tz Europe/Moscow

  # Fetch everything since a point (end defaults to now)
  %(prog)s ... --start "2026-11-20-10:00"

  # Fetch the 12 hours before a point (start defaults to the offset window)
  %(prog)s ... --end "2026-11-25-18:00"

  # Human-readable output: channel titles, whole-second timestamps
  %(prog)s ... --chat @ch --human

  # Fetch several channels at once
  %(prog)s ... --chat @a @b -1001234567890

  # Frame each message in a box
  %(prog)s ... --chat @ch --human --frame

  # Summarise with an LLM, falling back across models and endpoints
  %(prog)s ... --chat @ch --llm-prompt "Summarise the news" \\
      --llm-endpoint https://api.openai.com/v1 --llm-model gpt-4o-mini \\
      --llm-endpoint https://openrouter.ai/api/v1 --llm-model deepseek/deepseek-chat

  # Two providers, one key each, and a thinking level for the strong model
  %(prog)s ... --llm-prompt "Summarise" \\
      --llm-endpoint https://api.openai.com/v1 --llm-endpoint https://openrouter.ai/api/v1 \\
      --llm-model '[{"model": "gpt-5", "effort": "high"}, "gpt-5-mini"],deepseek/deepseek-chat' \\
      --llm-api-key "$OPENAI_KEY" --llm-api-key "$OPENROUTER_KEY"

  # Query every candidate at once and take the first answer
  %(prog)s ... --chat @ch --llm-mode parallel --llm-prompt "Summarise the news" \\
      --llm-endpoint https://api.openai.com/v1 --llm-model gpt-4o-mini

LLM keys come from TELEGRAM_GET_LLM_KEY (comma-separated); --llm-api-key flags
are appended to that list. One key is reused for all endpoints, otherwise the
Nth key pairs with the Nth --llm-endpoint. Models pair the same way; pass
--llm-all-models to try every model on every endpoint instead.

Brackets group values for pairing: "[a,b],c" with "m1,m2" sends m1 to a and b
and m2 to c. An unbracketed value is a group of its own, and a bracketed group
of several values receives every group on the other side; a single model still
covers every endpoint. One endpoint with several unbracketed models stays an
error - use --llm-all-models for that. Model entries may be JSON objects with an
"effort" thinking level; --llm-effort sets the default.

Media markers are opt-in: --media yes marks every attachment, --media <type>
enables only that type (comma-separated for several), and the default is no.
Media is never downloaded; the marker is what the LLM receives.
""",
    )

    parser.add_argument(
        "--generate-session", action="store_true",
        default=env_flag("TELEGRAM_GET_GENERATE_SESSION"),
        help="Interactively log in and print a StringSession, then exit "
             "(env: TELEGRAM_GET_GENERATE_SESSION)",
    )
    parser.add_argument(
        "--list-channels", action="store_true",
        default=env_flag("TELEGRAM_GET_LIST_CHANNELS"),
        help="List all channels (ID, title, username, invite link) and exit "
             "(env: TELEGRAM_GET_LIST_CHANNELS)",
    )
    parser.add_argument(
        "--api-id", type=int,
        default=env("TELEGRAM_GET_API_ID"),
        help="Telegram API ID (from my.telegram.org); env: TELEGRAM_GET_API_ID",
    )
    parser.add_argument(
        "--api-hash",
        default=env("TELEGRAM_GET_API_HASH"),
        help="Telegram API hash (from my.telegram.org); env: TELEGRAM_GET_API_HASH",
    )
    # Without a saved session the client falls back to an interactive phone
    # prompt on every run, which breaks automation.
    parser.add_argument(
        "--session-string",
        default=env("TELEGRAM_GET_SESSION_STRING"),
        help="Telethon StringSession for non-interactive authentication "
             "(env: TELEGRAM_GET_SESSION_STRING; not needed with --generate-session)",
    )
    parser.add_argument(
        "--chat", action="extend", nargs="+",
        default=env_list("TELEGRAM_GET_CHAT"),
        help="Channel username, invite link, or ID (space- or comma-separated, repeatable; "
             "required unless --list-channels or --generate-session; env: TELEGRAM_GET_CHAT)",
    )
    parser.add_argument(
        "--human", "--human-readable", action="store_true",
        default=env_flag("TELEGRAM_GET_HUMAN"),
        help="Show channel titles and whole-second timestamps without UTC offsets "
             "(env: TELEGRAM_GET_HUMAN)",
    )
    parser.add_argument(
        "--frame", "--box", action="store_true",
        default=env_flag("TELEGRAM_GET_FRAME"),
        help="Draw a box around each message (env: TELEGRAM_GET_FRAME)",
    )
    parser.add_argument(
        "--media", action="append", metavar="MODE",
        default=env_list("TELEGRAM_GET_MEDIA") or [],
        help="Mark attached media in the output: no (default), yes, or a "
             "comma-separated list of " + ", ".join(MEDIA_TYPES) + "; a type "
             "enables only that type (env: TELEGRAM_GET_MEDIA)",
    )
    # Telegram stores message dates in UTC; an explicit timezone makes
    # CLI-provided dates unambiguous and comparable.
    parser.add_argument(
        "--tz", default=env("TELEGRAM_GET_TZ", "UTC"),
        help="IANA timezone name for interpreting --start/--end (default: UTC; "
             "env: TELEGRAM_GET_TZ)",
    )
    parser.add_argument(
        "--socks-proxy", metavar="URL",
        default=env("TELEGRAM_GET_SOCKS_PROXY"),
        help="Route Telethon and LLM HTTP through a SOCKS5 proxy, e.g. "
             "socks5h://user:pass@127.0.0.1:1080 (env: TELEGRAM_GET_SOCKS_PROXY)",
    )

    rel = parser.add_argument_group("relative range")
    rel.add_argument("--offset-days", type=float, default=env("TELEGRAM_GET_OFFSET_DAYS", 0))
    rel.add_argument("--offset-hours", type=float, default=env("TELEGRAM_GET_OFFSET_HOURS", 0))
    rel.add_argument("--offset-minutes", type=float, default=env("TELEGRAM_GET_OFFSET_MINUTES", 0))
    rel.add_argument("--offset-seconds", type=float, default=env("TELEGRAM_GET_OFFSET_SECONDS", 0))

    abs_group = parser.add_argument_group("absolute range")
    abs_group.add_argument(
        "--start",
        default=env("TELEGRAM_GET_START"),
        help="Start datetime in --tz, e.g. '2026-11-20-10:00' (env: TELEGRAM_GET_START)",
    )
    abs_group.add_argument(
        "--end",
        default=env("TELEGRAM_GET_END"),
        help="End datetime in --tz, e.g. '2026-11-25-18:00' (env: TELEGRAM_GET_END)",
    )

    llm = parser.add_argument_group("LLM")
    llm.add_argument(
        "--llm-endpoint", action="append", metavar="URL",
        default=env_groups("TELEGRAM_GET_LLM_ENDPOINT"),
        help="Base URL (e.g. https://api.openai.com/v1) or full chat completions URL; "
             "repeatable, tried in order; group endpoints with [..] to pair them "
             "with model groups (env: TELEGRAM_GET_LLM_ENDPOINT)",
    )
    llm.add_argument(
        "--llm-api-key", action="append", metavar="KEY",
        default=env_list("TELEGRAM_GET_LLM_KEY"),
        help="Bearer token; one key for all endpoints or one per --llm-endpoint, "
             "paired in order (env: TELEGRAM_GET_LLM_KEY, comma-separated)",
    )
    llm.add_argument(
        "--llm-model", action="append", metavar="MODEL",
        default=env_groups("TELEGRAM_GET_LLM_MODEL"),
        help="Model name; one model for all endpoints or one per --llm-endpoint, "
             "paired in order; group models with [..] and set a thinking level "
             'with {"model": ..., "effort": ...} '
             "(env: TELEGRAM_GET_LLM_MODEL, comma-separated)",
    )
    llm.add_argument(
        "--llm-effort", metavar="LEVEL",
        default=env("TELEGRAM_GET_LLM_EFFORT"),
        help="Default thinking level for every model, sent as reasoning_effort "
             "(e.g. low, medium, high); a model object's \"effort\" overrides "
             'it, and "effort": "" opts that model out '
             "(env: TELEGRAM_GET_LLM_EFFORT)",
    )
    llm.add_argument(
        "--llm-all-models", action="store_true",
        default=env_flag("TELEGRAM_GET_LLM_ALL_MODELS"),
        help="Try every model on every endpoint instead of pairing models "
             "with endpoints by position (env: TELEGRAM_GET_LLM_ALL_MODELS)",
    )
    llm.add_argument(
        "--llm-prompt",
        default=env("TELEGRAM_GET_LLM_PROMPT"),
        help="System prompt; the script output is sent as the user message "
             "(env: TELEGRAM_GET_LLM_PROMPT)",
    )
    llm.add_argument(
        "--llm-prompt-file", metavar="PATH",
        default=env("TELEGRAM_GET_LLM_PROMPT_FILE"),
        help="Read the system prompt from a file (multi-line, keeps formatting); "
             "used when --llm-prompt is empty (env: TELEGRAM_GET_LLM_PROMPT_FILE)",
    )
    llm.add_argument(
        "--llm-mode", choices=("fallback", "parallel"),
        default=env("TELEGRAM_GET_LLM_MODE"),
        help="fallback (default): try candidates one by one; "
             "parallel: query all at once and take the first answer "
             "(env: TELEGRAM_GET_LLM_MODE)",
    )
    llm.add_argument(
        "--llm-priority", choices=("model", "endpoint"),
        default=env("TELEGRAM_GET_LLM_PRIORITY"),
        help="With --llm-all-models, what to switch first on non-rate-limit "
             "errors (default: model; env: TELEGRAM_GET_LLM_PRIORITY)",
    )
    llm.add_argument(
        "--llm-retries", type=int, metavar="N",
        default=env("TELEGRAM_GET_LLM_RETRIES"),
        help="Retries of the last candidate on rate limits, timeouts and empty "
             f"answers; default: {DEFAULT_LLM_RETRIES}, 0 disables "
             "(env: TELEGRAM_GET_LLM_RETRIES)",
    )
    llm.add_argument(
        "--llm-retry-delay", type=float, metavar="SEC",
        default=env("TELEGRAM_GET_LLM_RETRY_DELAY"),
        help="Initial rate-limit backoff in seconds, doubled each retry up to "
             f"{MAX_RETRY_DELAY:g} (default: 5; env: TELEGRAM_GET_LLM_RETRY_DELAY)",
    )
    llm.add_argument(
        "--llm-timeout", type=float, metavar="SEC",
        default=env("TELEGRAM_GET_LLM_TIMEOUT"),
        help="Per-request timeout in seconds (default: 120; env: TELEGRAM_GET_LLM_TIMEOUT)",
    )

    bot = parser.add_argument_group("Bot delivery")
    bot.add_argument(
        "--bot-url", default=env("TELEGRAM_GET_BOT_URL"), metavar="URL",
        help="POST the LLM answer to this bot endpoint (env: TELEGRAM_GET_BOT_URL)",
    )
    bot.add_argument(
        "--bot-publish-token", default=env("TELEGRAM_GET_BOT_PUBLISH_TOKEN"),
        metavar="TOKEN",
        help="X-Publish-Token for --bot-url (env: TELEGRAM_GET_BOT_PUBLISH_TOKEN)",
    )

    return parser


def parse_naive_datetime(value: str, tz: ZoneInfo) -> datetime:
    formats = (
        "%Y-%m-%d-%H:%M",      # 2026-11-26-18:00
        "%Y-%m-%d %H:%M",      # 2026-11-26 18:00
        "%Y-%m-%d-%H:%M:%S",   # 2026-11-26-18:00:00
        "%Y-%m-%d %H:%M:%S",   # 2026-11-26 18:00:00
    )
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    raise ValueError(
        f"Invalid datetime '{value}'. Expected 'YYYY-MM-DD-HH:MM' or "
        "'YYYY-MM-DD HH:MM' (seconds optional)."
    )


def resolve_time_range(
    args: argparse.Namespace,
    now_utc: datetime,
    tz: ZoneInfo,
) -> tuple[datetime, datetime]:
    # Either bound may be omitted: end defaults to now, start to the offset
    # window (12h by default) before end.
    delta = timedelta(
        days=args.offset_days,
        hours=args.offset_hours,
        minutes=args.offset_minutes,
        seconds=args.offset_seconds,
    )
    if delta == timedelta(0):
        delta = timedelta(hours=12)

    start = parse_naive_datetime(args.start, tz) if args.start is not None else None
    end = parse_naive_datetime(args.end, tz) if args.end is not None else None

    if end is None:
        end = now_utc
    if start is None:
        start = end - delta

    start = start.astimezone(timezone.utc)
    end = end.astimezone(timezone.utc)
    if start > end:
        raise ValueError("Start time must be before end time")
    return start, end


async def generate_session(
    api_id: int, api_hash: str, proxy: Optional[dict] = None
) -> None:
    client = TelegramClient(StringSession(), api_id, api_hash, proxy=proxy)
    await client.connect()
    try:
        phone = input("Phone number (e.g. +79991234567): ").strip()
        await client.send_code_request(phone)
        code = input("Verification code from Telegram: ").strip()
        try:
            await client.sign_in(phone, code=code)
        except SessionPasswordNeededError:
            password = input("Two-step verification password: ").strip()
            await client.sign_in(password=password)
        session_string = client.session.save()
        print("\nSession string (store it securely):\n")
        print(session_string)
        print(
            "\nUse it with --session-string in subsequent runs. "
            "Never share it — it grants full access to the account."
        )
    finally:
        await client.disconnect()


async def list_channels(client: TelegramClient) -> None:
    async for dialog in client.iter_dialogs(limit=None):
        if not isinstance(dialog.entity, Channel):
            continue
        entity = dialog.entity
        usernames = getattr(entity, "usernames", None)
        username = usernames[0].username if usernames else getattr(entity, "username", None)
        username_str = f"@{username}" if username else "—"
        invite_link = getattr(entity, "invite_link", None) or "—"
        kind = "broadcast" if getattr(entity, "broadcast", False) else "supergroup"
        print(
            f"ID: {dialog.id} | Kind: {kind} | Title: {entity.title} | "
            f"Username: {username_str} | Invite: {invite_link}"
        )


def chat_reference(chat: str) -> Union[str, PeerChannel]:
    # Numeric channel IDs must be wrapped in PeerChannel, otherwise Telethon
    # resolves them as user IDs.
    if chat.lstrip("-").isdigit():
        raw_id = chat.lstrip("-")
        if chat.startswith("-100"):
            raw_id = raw_id[3:]
        return PeerChannel(int(raw_id))
    return chat


MEDIA_TYPES = (
    "photo",
    "video",
    "video_note",
    "gif",
    "sticker",
    "voice",
    "audio",
    "document",
    "poll",
    "location",
    "venue",
    "contact",
    "dice",
    "game",
    "invoice",
    "story",
    "media",
)
MEDIA_ALL = frozenset(MEDIA_TYPES)
MEDIA_ALIASES = {"geo": "location"}


def parse_media(values: list[str]) -> frozenset[str]:
    """Turn the --media values into the set of enabled marker types."""
    names = {
        MEDIA_ALIASES.get(item.strip().lower(), item.strip().lower())
        for value in values
        for item in value.split(",")
        if item.strip()
    }
    if not names or names == {"no"}:
        return frozenset()
    if "no" in names:
        raise ValueError("--media no cannot be combined with other values")
    if "yes" in names:
        if len(names) > 1:
            raise ValueError("--media yes cannot be combined with media types")
        return MEDIA_ALL
    unknown = names - MEDIA_ALL
    if unknown:
        raise ValueError(
            "unknown --media value(s): "
            + ", ".join(sorted(unknown))
            + "; expected yes, no, or "
            + ", ".join(MEDIA_TYPES)
        )
    return frozenset(names)


async def fetch_channel_history(
    client: TelegramClient,
    chat: str,
    start: datetime,
    end: datetime,
    enabled: frozenset[str],
) -> list[Message]:
    chat_ref = chat_reference(chat)

    collected = []
    # Oldest to newest, so the loop can stop at the first message past `end`.
    async for message in client.iter_messages(chat_ref, reverse=True, offset_date=start):
        if message.date > end:
            break
        if message.text or media_label(message, enabled):
            collected.append(message)
    return collected


def _describe_document(message: Message) -> tuple[str, str]:
    document = message.document
    attributes = document.attributes if document else []
    if any(isinstance(attr, types.DocumentAttributeSticker) for attr in attributes):
        return "sticker", "[sticker]"
    if any(isinstance(attr, types.DocumentAttributeAnimated) for attr in attributes):
        return "gif", "[gif]"
    for attr in attributes:
        if isinstance(attr, types.DocumentAttributeVideo):
            if getattr(attr, "round_message", False):
                return "video_note", "[video note]"
            return "video", "[video]"
    for attr in attributes:
        if isinstance(attr, types.DocumentAttributeAudio):
            if getattr(attr, "voice", False):
                return "voice", "[voice]"
            return "audio", "[audio]"
    name = next(
        (
            attr.file_name
            for attr in attributes
            if isinstance(attr, types.DocumentAttributeFilename)
        ),
        None,
    )
    if name:
        return "document", f"[document: {name}]"
    return "document", "[document]"


def _describe_media(message: Message) -> Optional[tuple[str, str]]:
    media = getattr(message, "media", None)
    if media is None or isinstance(media, types.MessageMediaEmpty):
        return None
    if isinstance(media, types.MessageMediaWebPage):
        # The link itself is already part of the message text.
        return None
    if isinstance(media, types.MessageMediaPhoto):
        return "photo", "[photo]"
    if isinstance(media, types.MessageMediaDocument):
        return _describe_document(message)
    if isinstance(media, types.MessageMediaPoll):
        question = getattr(getattr(media, "poll", None), "question", None)
        return "poll", f"[poll: {question}]" if question else "[poll]"
    if isinstance(media, (types.MessageMediaGeo, types.MessageMediaGeoLive)):
        return "location", "[location]"
    if isinstance(media, types.MessageMediaVenue):
        title = getattr(media, "title", None)
        return "venue", f"[venue: {title}]" if title else "[venue]"
    if isinstance(media, types.MessageMediaContact):
        name = " ".join(
            part for part in (
                getattr(media, "first_name", ""),
                getattr(media, "last_name", ""),
            ) if part
        ).strip()
        return "contact", f"[contact: {name}]" if name else "[contact]"
    if isinstance(media, types.MessageMediaDice):
        emoticon = getattr(media, "emoticon", None)
        return "dice", f"[dice: {emoticon}]" if emoticon else "[dice]"
    if isinstance(media, types.MessageMediaGame):
        title = getattr(getattr(media, "game", None), "title", None)
        return "game", f"[game: {title}]" if title else "[game]"
    if isinstance(media, types.MessageMediaInvoice):
        title = getattr(media, "title", None)
        return "invoice", f"[invoice: {title}]" if title else "[invoice]"
    if isinstance(media, types.MessageMediaStory):
        return "story", "[story]"
    return "media", "[media]"


def media_label(message: Message, enabled: frozenset[str]) -> Optional[str]:
    """Return the marker for attached media when its type is enabled."""
    described = _describe_media(message)
    if described is None:
        return None
    kind, label = described
    return label if kind in enabled else None


def print_message(
    msg: Message,
    tz: ZoneInfo,
    frame: bool,
    enabled: frozenset[str],
) -> None:
    stamp = f"[{msg.date.astimezone(tz):%Y-%m-%d %H:%M:%S}]"
    text = msg.text or ""
    label = media_label(msg, enabled)
    body = f"{label} {text}" if label and text else (label or text)
    if not frame:
        print(f"  {stamp} {body}")
        return

    max_inner = min(shutil.get_terminal_size(fallback=(80, 24)).columns, 100) - 6
    lines = [stamp]
    for raw in body.splitlines() or [""]:
        lines.extend(textwrap.wrap(raw, width=max_inner) or [""])

    inner = max(len(line) for line in lines)
    print("  ┌" + "─" * (inner + 2) + "┐")
    for line in lines:
        print(f"  │ {line:<{inner}} │")
    print("  └" + "─" * (inner + 2) + "┘")


def chat_completions_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def split_top_level(text: str) -> list[str]:
    """Split on commas outside [], {} and JSON strings.

    Grouping with [] is how endpoint and model lists are paired: a bracketed
    group pairs with one group on the other side, while an unbracketed value is
    a group of its own. Only JSON double quotes inside {} delimit a string, so
    an apostrophe in a plain model name or URL is just a character.
    """
    parts: list[str] = []
    current: list[str] = []
    braces = 0
    depth = 0
    quote: Optional[str] = None
    escaped = False
    for char in text:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if quote is not None:
            current.append(char)
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "{" or char == "[":
            depth += 1
            if char == "{":
                braces += 1
        elif char == "}" or char == "]":
            depth -= 1
            if char == "}":
                braces -= 1
            if depth < 0 or braces < 0:
                raise ValueError(f"unbalanced brackets in {text!r}")
        elif char == '"' and braces > 0:
            quote = char
        elif char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if depth != 0 or braces != 0 or quote is not None:
        raise ValueError(f"unbalanced brackets or quotes in {text!r}")
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


class ModelSpec(NamedTuple):
    """A model and its thinking level.

    ``effort`` is None when the model inherits --llm-effort, and an empty
    string when it explicitly opts out of a default.
    """

    name: str
    effort: Optional[str] = None


def parse_model_spec(text: str) -> ModelSpec:
    """Parse a model name or a {"model": ..., "effort": ...} JSON object."""
    if not text.startswith("{"):
        return ModelSpec(text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid model object {text!r}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"model object {text!r} must be a JSON object")
    unknown = sorted(set(data) - {"model", "effort"})
    if unknown:
        raise ValueError(
            f"unknown key(s) {', '.join(unknown)} in model object {text!r}; "
            'expected "model" and "effort"'
        )
    name = data.get("model")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f'model object {text!r} needs a non-empty "model"')
    if "effort" in data:
        effort = data["effort"]
        if effort is None:
            effort = ""
        elif not isinstance(effort, str):
            raise ValueError(f'"effort" in model object {text!r} must be a string')
        effort = effort.strip()
    else:
        effort = None
    return ModelSpec(name.strip(), effort)


def _unquote(text: str) -> str:
    """Strip matching JSON double quotes; single quotes are left literal.

    Only double quotes are JSON syntax, so a quoted value is decoded with
    json.loads (escapes included) while 'name' keeps its quotes.
    """
    if len(text) < 2 or text[0] != text[-1] or text[0] != '"':
        return text
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return text[1:-1]
    return value if isinstance(value, str) else text[1:-1]


def _parse_groups(
    values: list[str],
    item_parser,
    option: str,
) -> list[list]:
    """Split option values into groups of parsed items."""
    groups: list[list] = []
    for value in values:
        for item in split_top_level(value):
            if not item.startswith("["):
                if item.endswith("]"):
                    raise ValueError(f"unbalanced group {item!r} in {option}")
                groups.append([item_parser(_unquote(item))])
                continue
            if not item.endswith("]"):
                raise ValueError(f"unbalanced group {item!r} in {option}")
            members = split_top_level(item[1:-1])
            if not members:
                raise ValueError(f"empty group '[]' in {option}")
            if any(member.startswith("[") for member in members):
                raise ValueError(f"nested groups are not supported in {option}")
            groups.append([item_parser(_unquote(member)) for member in members])
    return groups


def parse_endpoint_groups(values: list[str]) -> list[list[str]]:
    """Parse --llm-endpoint values into groups; endpoints are plain strings."""

    def endpoint(value: str) -> str:
        if value.startswith("{"):
            raise ValueError(
                f"{value!r} is not a valid endpoint; only --llm-model takes objects"
            )
        return value

    return _parse_groups(values, endpoint, "--llm-endpoint")


def parse_model_groups(values: list[str]) -> list[list[ModelSpec]]:
    """Parse --llm-model values into groups of ModelSpec."""
    return _parse_groups(values, parse_model_spec, "--llm-model")


DEFAULT_LLM_RETRIES = 6
MAX_RETRY_DELAY = 60.0


class LLMError(Exception):
    def __init__(
        self,
        message: str,
        rate_limited: bool = False,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.rate_limited = rate_limited
        self.retryable = retryable or rate_limited


class Candidate(NamedTuple):
    endpoint: str
    api_key: str
    model: str
    effort: Optional[str] = None


def pair_groups(
    endpoint_groups: list[list],
    model_groups: list[list[ModelSpec]],
) -> list[tuple[list, list[ModelSpec]]]:
    """Pair endpoint groups with model groups.

    Equal counts pair by position. A bracketed group of several values is a
    unit that receives every group on the other side, and a single model still
    covers every endpoint. Without brackets, one endpoint and several models
    stays an error; --llm-all-models is the way to run that.
    """
    if len(endpoint_groups) == len(model_groups):
        return list(zip(endpoint_groups, model_groups))
    if len(endpoint_groups) == 1 and len(endpoint_groups[0]) > 1:
        return [(endpoint_groups[0], models) for models in model_groups]
    if len(model_groups) == 1:
        return [(endpoints, model_groups[0]) for endpoints in endpoint_groups]
    raise ValueError(
        f"--llm-model must be given once or once per --llm-endpoint; got "
        f"{len(endpoint_groups)} endpoint group(s) and {len(model_groups)} "
        "model group(s) - group values with [..] so the counts match "
        "(or use --llm-all-models)"
    )


def build_candidates(
    endpoint_groups: list[list[str]],
    api_keys: list[str],
    model_groups: list[list[ModelSpec]],
    priority: str,
    all_models: bool = False,
    default_effort: Optional[str] = None,
) -> list[Candidate]:
    endpoints = [endpoint for group in endpoint_groups for endpoint in group]
    models = [spec for group in model_groups for spec in group]
    if len(api_keys) == 1:
        api_keys = api_keys * len(endpoints)
    if len(api_keys) != len(endpoints):
        raise ValueError("--llm-api-key must be given once or once per --llm-endpoint")

    # Keys pair with endpoints in flat order, so grouping does not affect them.
    keys = iter(api_keys)
    keyed_groups = [
        [(chat_completions_url(endpoint), next(keys)) for endpoint in group]
        for group in endpoint_groups
    ]

    def candidate(url: str, key: str, spec: ModelSpec) -> Candidate:
        effort = spec.effort if spec.effort is not None else default_effort
        return Candidate(url, key, spec.name, effort or None)

    if all_models:
        flat = [unit for group in keyed_groups for unit in group]
        if priority == "endpoint":
            return [
                candidate(url, key, spec)
                for spec in models
                for url, key in flat
            ]
        return [
            candidate(url, key, spec)
            for url, key in flat
            for spec in models
        ]

    return [
        candidate(url, key, spec)
        for units, specs in pair_groups(keyed_groups, model_groups)
        for url, key in units
        for spec in specs
    ]


def query_llm(
    endpoint: str,
    api_key: str,
    model: str,
    prompt: str,
    content: str,
    timeout: float,
    effort: Optional[str] = None,
) -> str:
    body: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": content},
        ],
    }
    if effort:
        # OpenAI-compatible thinking level; providers that do not support it
        # ignore unknown fields or reject the request like any other bad input.
        body["reasoning_effort"] = effort
    payload = json.dumps(body).encode("utf-8")

    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise LLMError(
            f"LLM request failed: HTTP {exc.code}: {detail}",
            rate_limited=exc.code == 429,
        ) from exc
    except urllib.error.URLError as exc:
        raise LLMError(
            f"LLM request failed: {exc.reason}",
            retryable=isinstance(exc.reason, TimeoutError),
        ) from exc
    except TimeoutError as exc:
        raise LLMError("LLM request timed out", retryable=True) from exc
    except json.JSONDecodeError as exc:
        raise LLMError(f"LLM response is not valid JSON: {exc}") from exc

    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"Unexpected LLM response: {body}") from exc

    # A blank 200 is not an answer: fail it so fallback tries the next candidate.
    if not isinstance(content, str) or not content.strip():
        raise LLMError(
            f"LLM returned an empty response from {model} at {endpoint}",
            retryable=True,
        )
    return content


def publish_to_bot(
    url: str, text: str, token: Optional[str], timeout: float = 10.0
) -> None:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Publish-Token"] = token
    payload = json.dumps({"text": text}).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


def query_fallback(
    candidates: list[Candidate],
    prompt: str,
    content: str,
    timeout: float,
    retries: Optional[int],
    retry_delay: float,
) -> str:
    index = 0
    retry = 0
    wait = retry_delay
    limit = DEFAULT_LLM_RETRIES if retries is None else retries
    while True:
        candidate = candidates[index]
        print(f"Trying {candidate.model} at {candidate.endpoint}...", file=sys.stderr)
        try:
            return query_llm(
                candidate.endpoint,
                candidate.api_key,
                candidate.model,
                prompt,
                content,
                timeout,
                candidate.effort,
            )
        except LLMError as exc:
            if index + 1 < len(candidates):
                print(f"{exc}; trying the next candidate", file=sys.stderr)
                index += 1
                continue
            if not exc.retryable:
                raise
            if retry >= limit:
                raise
            print(f"Retrying in {wait:g}s...", file=sys.stderr)
            time.sleep(wait)
            retry += 1
            wait = min(wait * 2, MAX_RETRY_DELAY)


def query_parallel_once(
    candidates: list[Candidate],
    prompt: str,
    content: str,
    timeout: float,
) -> str:
    results = queue.Queue()

    def worker(candidate: Candidate) -> None:
        try:
            answer = query_llm(
                candidate.endpoint,
                candidate.api_key,
                candidate.model,
                prompt,
                content,
                timeout,
                candidate.effort,
            )
        except LLMError as exc:
            results.put((False, exc))
        else:
            results.put((True, answer))

    for candidate in candidates:
        threading.Thread(target=worker, args=(candidate,), daemon=True).start()

    errors = []
    for _ in candidates:
        ok, value = results.get()
        if ok:
            return value
        errors.append(value)

    raise LLMError(
        "; ".join(str(error) for error in errors),
        rate_limited=any(error.rate_limited for error in errors),
        retryable=any(error.retryable for error in errors),
    )


def query_parallel(
    candidates: list[Candidate],
    prompt: str,
    content: str,
    timeout: float,
    retries: Optional[int],
    retry_delay: float,
) -> str:
    retry = 0
    wait = retry_delay
    limit = DEFAULT_LLM_RETRIES if retries is None else retries
    while True:
        print(f"Querying {len(candidates)} candidate(s) in parallel...", file=sys.stderr)
        try:
            return query_parallel_once(candidates, prompt, content, timeout)
        except LLMError as exc:
            if not exc.retryable:
                raise
            if retry >= limit:
                raise
            print(f"Retrying in {wait:g}s...", file=sys.stderr)
            time.sleep(wait)
            retry += 1
            wait = min(wait * 2, MAX_RETRY_DELAY)


async def async_main(
    args: argparse.Namespace,
    tz: ZoneInfo,
    start: Optional[datetime],
    end: Optional[datetime],
) -> None:
    if args.generate_session:
        await generate_session(
            args.api_id,
            args.api_hash,
            telethon_proxy(args.proxy) if getattr(args, "proxy", None) else None,
        )
        return

    tg_proxy = telethon_proxy(args.proxy) if getattr(args, "proxy", None) else None
    try:
        client = TelegramClient(
            StringSession(args.session_string), args.api_id, args.api_hash,
            proxy=tg_proxy,
        )
    except ValueError as exc:
        sys.exit(f"Invalid --session-string: {exc}")

    await client.connect()
    try:
        if not await client.is_user_authorized():
            sys.exit("Session string is not authorised; run with --generate-session to create one.")

        if args.list_channels:
            await list_channels(client)
            return

        if args.human:
            print(
                f"Fetching from {start.astimezone(tz):%Y-%m-%d %H:%M:%S} "
                f"to {end.astimezone(tz):%Y-%m-%d %H:%M:%S} ({args.tz})"
            )
            print(f"UTC range: {start:%Y-%m-%d %H:%M:%S} — {end:%Y-%m-%d %H:%M:%S}\n")
        else:
            print(f"Fetching from {start.astimezone(tz)} to {end.astimezone(tz)} ({args.tz})")
            print(f"UTC range: {start} — {end}\n")

        for chat in args.chat:
            if args.human:
                try:
                    entity = await client.get_entity(chat_reference(chat))
                except ValueError:
                    title = chat
                else:
                    title = getattr(entity, "title", None) or chat
                print(f'=== "{title}" ===')
            else:
                print(f"=== {chat} ===")
            messages = await fetch_channel_history(
                client, chat, start, end, args.media
            )
            if not messages:
                print("  (no messages in range)\n")
                continue
            for msg in messages:
                print_message(msg, tz, args.frame, args.media)
            print(f"  — {len(messages)} message(s)\n")
    finally:
        await client.disconnect()


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    try:
        args.media = parse_media(args.media)
    except ValueError as exc:
        parser.error(str(exc))

    if args.chat:
        args.chat = [
            chat.strip()
            for value in args.chat
            for chat in value.split(",")
            if chat.strip()
        ]

    if not args.llm_prompt and args.llm_prompt_file:
        try:
            args.llm_prompt = Path(args.llm_prompt_file).read_text(encoding="utf-8")
        except OSError as exc:
            parser.error(f"cannot read --llm-prompt-file: {exc}")

    proxy = None
    if args.socks_proxy:
        try:
            proxy = parse_socks_proxy(args.socks_proxy)
        except ValueError as exc:
            parser.error(str(exc))
        if not PROXY_AVAILABLE:
            parser.error("python-socks is not installed; cannot use --socks-proxy")
        urllib.request.install_opener(proxy_opener(proxy))
    args.proxy = proxy

    try:
        tz = ZoneInfo(args.tz)
    except ZoneInfoNotFoundError:
        parser.error(f"Unknown timezone: {args.tz}")

    endpoints = args.llm_endpoint or []
    models = args.llm_model or []
    api_keys = args.llm_api_key or []
    mode = args.llm_mode or "fallback"
    priority = args.llm_priority or "model"
    default_effort = args.llm_effort.strip() if args.llm_effort else None
    retry_delay = 5.0 if args.llm_retry_delay is None else args.llm_retry_delay
    timeout = 120.0 if args.llm_timeout is None else args.llm_timeout
    llm_requested = bool(
        endpoints
        or models
        or api_keys
        or args.llm_effort
        or args.llm_prompt
        or args.llm_prompt_file
        or args.llm_mode
        or args.llm_priority
        or args.llm_all_models
        or args.llm_retries is not None
        or args.llm_retry_delay is not None
        or args.llm_timeout is not None
    )

    if args.bot_url and not llm_requested:
        parser.error("--bot-url requires LLM mode")

    candidates = []
    if llm_requested:
        if args.generate_session:
            parser.error("LLM options cannot be used with --generate-session")
        if not endpoints or not models or not args.llm_prompt:
            parser.error(
                "--llm-endpoint, --llm-model and --llm-prompt are required for LLM mode"
            )
        if not api_keys:
            parser.error("--llm-api-key (or TELEGRAM_GET_LLM_KEY) is required for LLM mode")
        if args.llm_retries is not None and args.llm_retries < 0:
            parser.error("--llm-retries must be >= 0")
        if args.llm_retry_delay is not None and args.llm_retry_delay < 0:
            parser.error("--llm-retry-delay must be >= 0")
        if args.llm_timeout is not None and args.llm_timeout <= 0:
            parser.error("--llm-timeout must be > 0")
        try:
            candidates = build_candidates(
                parse_endpoint_groups(endpoints),
                api_keys,
                parse_model_groups(models),
                priority,
                args.llm_all_models,
                default_effort,
            )
        except ValueError as exc:
            parser.error(str(exc))

    if args.api_id is None:
        parser.error("--api-id is required (or set TELEGRAM_GET_API_ID)")

    if not args.api_hash:
        parser.error("--api-hash is required (or set TELEGRAM_GET_API_HASH)")

    if not args.generate_session and not args.session_string:
        parser.error(
            "--session-string (or TELEGRAM_GET_SESSION_STRING) is required "
            "unless --generate-session is used"
        )

    start = end = None
    if not args.generate_session and not args.list_channels:
        if not args.chat:
            parser.error("--chat is required unless --list-channels or --generate-session is used")
        try:
            start, end = resolve_time_range(args, datetime.now(timezone.utc), tz)
        except ValueError as exc:
            parser.error(str(exc))

    if llm_requested:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            asyncio.run(async_main(args, tz, start, end))
        try:
            if mode == "parallel":
                answer = query_parallel(
                    candidates,
                    args.llm_prompt,
                    buffer.getvalue(),
                    timeout,
                    args.llm_retries,
                    retry_delay,
                )
            else:
                answer = query_fallback(
                    candidates,
                    args.llm_prompt,
                    buffer.getvalue(),
                    timeout,
                    args.llm_retries,
                    retry_delay,
                )
        except LLMError as exc:
            sys.exit(str(exc))
        if args.bot_url:
            try:
                publish_to_bot(args.bot_url, answer, args.bot_publish_token)
            except (urllib.error.URLError, OSError) as exc:
                sys.exit(f"Failed to publish to bot: {exc}")
        else:
            print(answer)
    else:
        asyncio.run(async_main(args, tz, start, end))


if __name__ == "__main__":
    main()
