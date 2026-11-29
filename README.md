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

<details>
<summary>systemd</summary>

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

You can install systemd files yourself or just run code with venv:

```bash
git clone https://github.com/fkzys/news_bot.git
cd news_bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Run the scripts from the checkout (`bin/telegram_get.py`, `bin/telegram_bot.py` with `.venv/bin/python`) or copy them anywhere and point them at the venv.\
`telegram_bot.py` is stdlib-only; only `telegram_get.py` needs `telethon`.

</details>

<details>
<summary>quadlets rootless</summary>

Rootless Podman runs the pod in your own systemd user manager. The pod and containers live in [`quadlet/rootless/`](quadlet/rootless) and the shared timers in [`quadlet/`](quadlet); the paths resolve through the `%h` specifier and the pod maps your user to the image's uid 10001 (`UserNS=keep-id`), so the state mount stays writable.

```bash
install -d -m 700 ~/.config/news_bot ~/.local/state/news_bot
install -d -m 755 ~/.config/containers/systemd ~/.config/systemd/user
install -m 600 etc/news_bot.conf ~/.config/news_bot/news_bot.conf
install -m 600 etc/telegram_get.conf ~/.config/news_bot/telegram_get.conf
install -m 644 quadlet/rootless/news_bot.pod quadlet/rootless/1-news_bot.container quadlet/rootless/2-telegram_get@.container ~/.config/containers/systemd/
install -m 644 quadlet/telegram_get-morning.timer quadlet/telegram_get-evening.timer ~/.config/systemd/user/
```

Fill in `~/.config/news_bot/news_bot.conf` and `~/.config/news_bot/telegram_get.conf` (bot token, API credentials, channels; see [usage](docs/usage.md#configuration)), then start the pod and timers:

```bash
systemctl --user daemon-reload
systemctl --user enable --now 1-news_bot.service
systemctl --user enable --now telegram_get-morning.timer telegram_get-evening.timer
```

Run one window on demand: `systemctl --user start 2-telegram_get@4.service`.

To keep the user manager running without an active login (so the pod starts at boot), enable lingering once: `loginctl enable-linger "$USER"`.

</details>

<details>
<summary>quadlets rootful</summary>

The pod and containers in [`quadlet/rootful/`](quadlet/rootful) (shared timers in [`quadlet/`](quadlet)) run the published image (`ghcr.io/fkzys/news_bot:latest`, built in CI) under systemd in a single pod (`news_bot.pod`).\
Config lives in `/opt/news_bot/config/`, state in `/opt/news_bot/state/` (both outside `/etc`); the bot publishes `127.0.0.1:8787` and `telegram_get` reaches it on the pod's shared loopback at `http://127.0.0.1:8787/publish`.

```bash
sudo install -d -m755 /opt/news_bot/config /opt/news_bot/state
sudo install -m644 quadlet/rootful/news_bot.pod quadlet/rootful/1-news_bot.container quadlet/rootful/2-telegram_get@.container /etc/containers/systemd/
sudo install -m644 quadlet/telegram_get-morning.timer quadlet/telegram_get-evening.timer /etc/systemd/system/
sudo install -m600 etc/news_bot.conf /opt/news_bot/config/news_bot.conf
sudo install -m600 etc/telegram_get.conf /opt/news_bot/config/telegram_get.conf
```

Fill in `/opt/news_bot/config/news_bot.conf` and `/opt/news_bot/config/telegram_get.conf`\
(bot token, API credentials, channels; `TELEGRAM_GET_LLM_KEY` and `TELEGRAM_GET_LLM_MODEL` take one value for all LLM endpoints or a comma-separated value per endpoint and `TELEGRAM_GET_LLM_ALL_MODELS=1` restores the Cartesian product).\

For a multi-line LLM prompt, install it 0644 (`sudo install -m644 prompt.md /opt/news_bot/config/telegram_get.prompt`; the container runs as uid 10001 so a 0600 root-owned file is unreadable) and set `TELEGRAM_GET_LLM_PROMPT_FILE=/app/config/telegram_get.prompt` in `telegram_get.conf`, then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now 1-news_bot.service
sudo systemctl enable --now telegram_get-morning.timer telegram_get-evening.timer
```

Run one window on demand with the generated service — the `.container` file is Quadlet's source, not a unit: `sudo systemctl start 2-telegram_get@4.service`.

Container and Arch-package installs both bind `127.0.0.1:8787`, so use one or the other.

</details>

## Requirements

- Python
- [`telethon`](https://docs.telethon.dev)
- [`python-socks`](https://github.com/romis2012/python-socks) — SOCKS5 support
- Telegram API credentials (`api_id`, `api_hash`) from <https://my.telegram.org>
- A bot token from [@BotFather](https://t.me/BotFather)

## License

AGPL-3.0-or-later
