# news_bot

[![CI](https://github.com/fkzys/news_bot/actions/workflows/ci.yml/badge.svg)](https://github.com/fkzys/news_bot/actions/workflows/ci.yml)
![License](https://img.shields.io/github/license/fkzys/news_bot)

Fetch messages from Telegram channels, optionally summarise them with an LLM, and broadcast the result to subscribers through a Bot API daemon.

- `bin/telegram_get.py` — fetch a time range from one or more channels, optionally summarise it with an LLM, and publish it to stdout or to the bot.
- `bin/telegram_bot.py` — long-poll the Bot API, authorise subscribers from a token file, and broadcast whatever it is told to publish.

## Docs

- **[usage](docs/usage.md)** — flags, environment variables and examples.
- **[notes](docs/notes.md)** — how the package is wired: users, units, timer, state.
- **[tests](tests/README.md)** — the pytest suites.

## Install

### Arch Linux

```bash
makepkg -si
```

The package creates the system users `news_bot` and `telegram_get`, installs the scripts under `/opt/news_bot` and `/opt/telegram_get`, and ships two units plus two timers.\
Configure them in `/etc/news_bot.conf` and `/etc/telegram_get.conf` (see [usage](docs/usage.md#configuration)); the shared publish token is generated at install.

```bash
systemctl enable --now news_bot.service
systemctl enable --now telegram_get-morning.timer telegram_get-evening.timer
```

Uninstall:

```bash
systemctl disable --now news_bot.service telegram_get-morning.timer telegram_get-evening.timer
pacman -Rns news_bot
```

### Other distributions

```bash
git clone https://github.com/fkzys/news_bot.git
cd news_bot
python3 -m venv .venv
.venv/bin/pip install telethon==1.46.0
```

Run the scripts from the checkout (`bin/telegram_get.py`, `bin/telegram_bot.py` with `.venv/bin/python`) or copy them anywhere and point them at the venv.\
`telegram_bot.py` is stdlib-only; only `telegram_get.py` needs `telethon`.

## Requirements

- Python
- [`telethon`](https://docs.telethon.dev) — version pinned in `systemd/system/telegram_get@.service`
- Telegram API credentials (`api_id`, `api_hash`) from <https://my.telegram.org>
- A bot token from [@BotFather](https://t.me/BotFather)

## License

AGPL-3.0-or-later
