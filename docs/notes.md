# news_bot

## Runtime layout

- `news_bot.service` runs `telegram_bot.py`.
- `telegram_get@<hours>.service` runs one fetch window and is started by the timers. It is not enabled on its own.
- The Arch package creates `news_bot` and `telegram_get` as `nologin` users with homes under `/var/lib/`.
- Native config: `/etc/news_bot.conf` and `/etc/telegram_get.conf`; state: `/var/lib/news_bot/`.
- Podman config and state: `/opt/news_bot/config/` and `/opt/news_bot/state/` (rootful), or `~/.config/news_bot/` and `~/.local/state/news_bot/` (rootless).
- `telegram_get` runs from `/var/lib/telegram_get/venv`. The first run creates it and installs `requirements.txt`, so it needs network access.

## Schedule

`telegram_get-morning.timer` fires at 08:00 -> `telegram_get@14.service` (18:00-08:00). `telegram_get-evening.timer` fires at 18:00 -> `telegram_get@10.service` (08:00-18:00).

The timer's `OnCalendar` and the service instance's `<hours>` must describe the same window: the instance is the window length ending at the fire time. To add a run, copy a timer, set both values, and enable it.

## Publish token

`news_bot.install` generates a 32-byte hex token on first install and writes it to `TELEGRAM_BOT_PUBLISH_TOKEN` in `/etc/news_bot.conf` and `TELEGRAM_GET_BOT_PUBLISH_TOKEN` in `/etc/telegram_get.conf`. A non-empty value in either file is reused and copied to the other, so an upgrade never rotates it.

`telegram_bot.py` rejects a non-loopback `--listen-host` when no token is set. To rotate the token, set the same new value in both files and restart both units.

## State

- Subscriber tokens: `/var/lib/news_bot/tokens.txt` (created `0600` if absent).
- Authorised chats: `/var/lib/news_bot/authorized.json`, keyed by token hash.
- There is no database: the publish outbox is in memory, so a message queued just before a restart is lost.

## Language

`telegram_bot.py` localises its own messages with `--language` / `TELEGRAM_BOT_LANGUAGE` (`en` or `ru`, default `en`). The summary language comes from the LLM prompt passed to `telegram_get.py`.

## LLM candidates

Endpoints, models, and keys pair by position: one value is reused for every endpoint, otherwise the Nth value goes with the Nth endpoint. Keys ignore grouping and pair with endpoints in flat order, so a multi-provider list needs one key per provider.

`[..]` groups pair values as a unit; an unbracketed value is a group of one. Group counts must match, except that a bracketed group of several values receives every group on the other side: `[a,b]` with `m1,m2` tries both models on both endpoints, and one model still covers every endpoint. Without brackets, one endpoint with several models is an error; `--llm-all-models` is the way to run that. It ignores grouping and builds the Cartesian product, and `--llm-priority` only reorders that product; paired candidates keep the order they were written in.

Quotes are JSON syntax only: a double-quoted group member is decoded as a JSON string, single quotes are literal, and a comma inside a quoted name in a group (`["a,b"]`) still splits it.

A model entry can be `{"model": "...", "effort": "..."}`. `effort` is sent as `reasoning_effort`, an OpenAI-compatible field that providers pass through or reject as bad input. `--llm-effort` is the default for plain entries; `"effort": ""` or `null` opts one model out.
