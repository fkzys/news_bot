# news_bot

## How it is wired

The Arch package is a local package (`PKGBUILD`): `makepkg` builds from the checkout and downloads nothing.

- Two system users, `news_bot` and `telegram_get`, both `nologin`, created from `systemd/sysusers.d/news_bot.conf` with `/var/lib/<user>` as home.
- `news_bot.service` — `Type=simple` daemon, `Restart=on-failure`, no timer.
- `telegram_get@.service` — `Type=oneshot` template; the instance is the window length in hours, passed as `--offset-hours %i`. It is not enabled on its own.
- `telegram_get-morning.timer` (08:00 → `telegram_get@14.service`) and `telegram_get-evening.timer` (18:00 → `telegram_get@10.service`) drive it; both use `Persistent=true` and `AccuracySec=1s`, and are ordered after `news_bot.service`.
- `telegram_get` runs from a private venv at `/var/lib/telegram_get/venv`; `ExecStartPre` creates it under `flock` and pip-installs `telethon` on first start, so that run needs network.

### Changing the schedule

A timer's `OnCalendar` and its `Unit=telegram_get@<hours>.service` must agree: `<hours>` is the window length ending at the fire time. The shipped pair is 08:00/14 h (18:00–08:00) and 18:00/10 h (08:00–18:00). To add a run, copy a timer, set both values, and enable it.

## State

- Subscriber tokens: `/var/lib/news_bot/tokens.txt` (created `0600` if absent).
- Authorised chats: `/var/lib/news_bot/authorized.json`, keyed by token hash.

## LLM candidates

`--llm-endpoint` and `--llm-model` are tried in order. `--llm-mode parallel` queries every candidate at once and takes the first answer; `fallback` goes one by\
one. Rate-limited candidates are retried with exponential backoff (`--llm-retry-delay`), and `--llm-priority` picks whether a non-rate-limit error moves to the next\
model or the next endpoint first.
