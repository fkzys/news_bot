# news_bot

## How it is wired

The Arch package is a local package (`PKGBUILD`): `makepkg` builds from the checkout and downloads nothing.

- Two system users, `news_bot` and `telegram_get`, both `nologin`, created from `systemd/sysusers.d/news_bot.conf` with `/var/lib/<user>` as home.
- `news_bot.service` — `Type=simple` daemon, `Restart=on-failure`, no timer.
- `telegram_get@.service` — `Type=oneshot` template; the instance is the window length in hours, passed as `--offset-hours %i`. It is not enabled on its own.
- `telegram_get-morning.timer` (08:00 → `telegram_get@14.service`) and `telegram_get-evening.timer` (18:00 → `telegram_get@10.service`) drive it; both use `Persistent=false` and `AccuracySec=1s`, and are ordered after `news_bot.service`.
- `telegram_get` runs from a private venv at `/var/lib/telegram_get/venv`; `ExecStartPre` creates it under `flock` and pip-installs from `requirements.txt` (the pinned `telethon` and `python-socks`), reinstalling only if the venv is missing or has a different version, so the first matching run needs network.
- `news_bot.install` generates the shared `/publish` token on first install and keeps it identical in both config files; an existing token is preserved, so upgrades never rotate it.

### Changing the schedule

A timer's `OnCalendar` and its `Unit=telegram_get@<hours>.service` must agree: `<hours>` is the window length ending at the fire time. The shipped pair is 08:00/14 h (18:00–08:00) and 18:00/10 h (08:00–18:00). To add a run, copy a timer, set both values, and enable it.

## Publish token

`news_bot.install` writes a 32-byte `/dev/urandom` token (hex) into `TELEGRAM_BOT_PUBLISH_TOKEN` (`/etc/news_bot.conf`) and `TELEGRAM_GET_BOT_PUBLISH_TOKEN` (`/etc/telegram_get.conf`) on first install, so the bot and `telegram_get` share it without manual copying. A non-empty token in either file is reused (and copied to the other), so an upgrade never rotates the secret. `telegram_bot.py` refuses a non-loopback `--listen-host` when no token is set.

## State

- Subscriber tokens: `/var/lib/news_bot/tokens.txt` (created `0600` if absent).
- Authorised chats: `/var/lib/news_bot/authorized.json`, keyed by token hash.
- There is no database: the publish outbox is an in-memory `queue.Queue`, so a message queued just before a restart is lost — intentional.

## Language

`telegram_bot.py` localises its own messages with `--language` / `TELEGRAM_BOT_LANGUAGE` (`en` or `ru`, default `en`). The summary language is not set here: it comes from the LLM prompt on the fetch side (`--llm-prompt` / `TELEGRAM_GET_LLM_PROMPT`).

## LLM candidates

`--llm-endpoint` and `--llm-model` pair by position: one model is reused for every endpoint, otherwise the Nth model goes with the Nth endpoint. `--llm-all-models` switches to the Cartesian product, where `--llm-priority` picks whether a non-rate-limit error moves to the next model or the next endpoint first. `--llm-mode parallel` queries every candidate at once and takes the first answer; `fallback` goes one by\
one. Rate-limited candidates (HTTP `429` only) are retried with exponential backoff (`--llm-retry-delay`, capped at 60 s) up to `--llm-retries` times (default `6`)\
on the last candidate.\

`--llm-api-key` / `TELEGRAM_GET_LLM_KEY` binds to endpoints by position: one key is reused for every endpoint, otherwise the Nth key pairs with the Nth `--llm-endpoint` (same order). Any other count is rejected.

## SOCKS5 proxy

Both binaries accept `--socks-proxy` / `TELEGRAM_GET_SOCKS_PROXY` / `TELEGRAM_BOT_SOCKS_PROXY` as `socks5[h]://[user:password@]host:port`. On the fetch side it wraps Telethon (through its `proxy=` hook) and the LLM HTTP calls; on the bot side it wraps the Bot API.\
`socks5h://` resolves hostnames at the proxy, `socks5://` locally; loopback destinations (the `/publish` endpoint, local test servers) always bypass the proxy.\
Backed by `python-socks`, pinned in `requirements.txt` and also used by Telethon itself.

## Containers

`Dockerfile` builds a single `python:3.14-alpine` image with both scripts and `telethon` from `requirements.txt`; `make build` tags it `ghcr.io/fkzys/news_bot:<pkgver>` and `:latest`.

`quadlet/` holds the Podman deployment: the shared timers sit at its root and the pod and containers come in two variants.

- `telegram_get-{morning,evening}.timer` — same schedule as the native units; `Unit=2-telegram_get@<hours>.service`, the unit Quadlet generates from the `.container`; installed into the same manager as the variant below.

The variants differ only in where the units install and where config and state live — `rootful/` uses `/etc/containers/systemd/` and `/etc/systemd/system/` with config in `/opt/news_bot/config/` and state in `/opt/news_bot/state/`, while `rootless/` uses `~/.config/containers/systemd/` and `~/.config/systemd/user/` with config in `~/.config/news_bot/` and state in `~/.local/state/news_bot/` via the `%h` specifier and `UserNS=keep-id:uid=10001,gid=10001`. Each variant has:

- `news_bot.pod` — one pod for both containers; publishes `127.0.0.1:8787`.
- `1-news_bot.container` — the daemon; keeps state in the mounted volume (at `/app/state`, chowned to the non-root `news_bot` user via `:U`).
- `2-telegram_get@.container` — `Type=oneshot` template; Quadlet generates `2-telegram_get@.service`, so run one window with `systemctl start 2-telegram_get@<hours>.service` (the `.container` is the source, not a unit); the instance is the window length, passed as `--offset-hours %i`.

The container config is copied from `etc/` at install; the config directory is mounted read-only at `/app/config`, so a multi-line LLM prompt goes in `telegram_get.prompt` (mode 0644, and the directory needs `o+x`; the container runs as uid 10001, so a 0600 root-owned file is unreadable) and `TELEGRAM_GET_LLM_PROMPT_FILE=/app/config/telegram_get.prompt` is set in the config file, not the quadlet.\
Because both containers run in the same pod, `telegram_get` reaches the bot on the shared loopback at `http://127.0.0.1:8787/publish`; the bot's `--listen-host 0.0.0.0` is the only container-specific flag.\
Container and Arch-package installs both bind `127.0.0.1:8787`, so use one or the other.
