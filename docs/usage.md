# news_bot

## Configuration

Every flag has an environment-variable equivalent: `TELEGRAM_GET_*` for `telegram_get.py`, `TELEGRAM_BOT_*` for `telegram_bot.py`.\
A flag on the command line overrides its environment variable. Boolean flags accept `1`, `true`, `yes` or `on`.

Both binaries are configured through `EnvironmentFile`s that hold the secrets (mode 600): `/etc/telegram_get.conf` and `/etc/news_bot.conf` under systemd, `/opt/news_bot/config/` under Podman.\
`--chat`, `--llm-endpoint`, `--llm-model` and `--llm-api-key` are repeatable; their environment variables take a comma-separated list, and flags added on the command line extend that list.

For a multi-line system prompt with formatting, put it in a file and point `--llm-prompt-file` / `TELEGRAM_GET_LLM_PROMPT_FILE` at it; the file is read verbatim and `--llm-prompt` wins when set.

Both binaries accept `--socks-proxy` / `TELEGRAM_*_SOCKS_PROXY` for outbound traffic: on the fetch side it covers Telethon and the LLM HTTP calls, on the bot side the Bot API.\
Use `socks5h://` to resolve names at the proxy (no DNS leak), `socks5://` to resolve locally; loopback destinations always connect directly.

In a rootless Podman pod, a SOCKS proxy listening on the host's loopback is not reachable at `127.0.0.1`: add `Network=pasta:--map-host-loopback,169.254.1.3` to the rootless pod and use `169.254.1.3:<port>` in the proxy URL.

### telegram_get.py

| Flag | Env | Description |
|---|---|---|
| `--api-id` | `TELEGRAM_GET_API_ID` | Telegram API ID (required) |
| `--api-hash` | `TELEGRAM_GET_API_HASH` | Telegram API hash |
| `--session-string` | `TELEGRAM_GET_SESSION_STRING` | Telethon `StringSession` |
| `--chat` | `TELEGRAM_GET_CHAT` | Channels (comma- or space-separated, repeatable) |
| `--tz` | `TELEGRAM_GET_TZ` | Timezone for `--start`/`--end` (default `UTC`) |
| `--socks-proxy` | `TELEGRAM_GET_SOCKS_PROXY` | SOCKS5 URL for Telethon and LLM HTTP (`socks5://` or `socks5h://`) |
| `--start` / `--end` | `TELEGRAM_GET_START` / `TELEGRAM_GET_END` | Absolute range |
| `--offset-days` … `--offset-seconds` | `TELEGRAM_GET_OFFSET_*` | Relative window (default `0`) |
| `--human` / `--frame` | `TELEGRAM_GET_HUMAN` / `TELEGRAM_GET_FRAME` | Output style |
| `--media` | `TELEGRAM_GET_MEDIA` | `no` (default), `yes`, or comma-separated media types; a type enables only itself |
| `--generate-session` / `--list-channels` | `TELEGRAM_GET_GENERATE_SESSION` / `TELEGRAM_GET_LIST_CHANNELS` | One-shot modes |
| `--llm-endpoint` | `TELEGRAM_GET_LLM_ENDPOINT` | Endpoint(s), comma-separated |
| `--llm-model` | `TELEGRAM_GET_LLM_MODEL` | Model(s), comma-separated; one model is reused for all endpoints, otherwise the Nth model pairs with the Nth `--llm-endpoint` |
| `--llm-all-models` | `TELEGRAM_GET_LLM_ALL_MODELS` | Try every model on every endpoint (Cartesian product) instead of pairing models with endpoints |
| `--llm-prompt` | `TELEGRAM_GET_LLM_PROMPT` | System prompt; the script output is the user message |
| `--llm-prompt-file` | `TELEGRAM_GET_LLM_PROMPT_FILE` | Path to a prompt file (multi-line/formatting); used when `--llm-prompt` is empty |
| `--llm-api-key` | `TELEGRAM_GET_LLM_KEY` | Bearer token(s); one key is reused for all endpoints, otherwise the Nth key pairs with the Nth `--llm-endpoint` |
| `--llm-mode` | `TELEGRAM_GET_LLM_MODE` | `fallback` (default) or `parallel` |
| `--llm-priority` | `TELEGRAM_GET_LLM_PRIORITY` | `model` (default) or `endpoint`; only used with `--llm-all-models` |
| `--llm-retries` | `TELEGRAM_GET_LLM_RETRIES` | Rate-limit retries of the last candidate (default `6`, `0` disables) |
| `--llm-retry-delay` | `TELEGRAM_GET_LLM_RETRY_DELAY` | Initial backoff in seconds, doubled each retry up to 60 (default `5`) |
| `--llm-timeout` | `TELEGRAM_GET_LLM_TIMEOUT` | Per-request timeout in seconds (default `120`) |
| `--bot-url` | `TELEGRAM_GET_BOT_URL` | Publish endpoint of `telegram_bot.py` |
| `--bot-publish-token` | `TELEGRAM_GET_BOT_PUBLISH_TOKEN` | `X-Publish-Token` for that endpoint |

LLM keys bind to endpoints **by position**: with `--llm-endpoint A --llm-endpoint B`, pass `--llm-api-key kA --llm-api-key kB` (or `TELEGRAM_GET_LLM_KEY=kA,kB`) so `kA` is used for `A` and `kB` for `B`. A single key is reused for every endpoint; any other count is an error.

Models bind the same way: `--llm-model mA --llm-model mB` (or `TELEGRAM_GET_LLM_MODEL=mA,mB`) sends `mA` to `A` and `mB` to `B`; a single model is reused for every endpoint. Pass `--llm-all-models` to try every model on every endpoint instead, in which case `--llm-priority` chooses whether errors move to the next model or the next endpoint first. To try several models on the same endpoint, repeat the endpoint with each model.

Session and channel helpers:

```bash
# interactive login, prints a session string
telegram_get.py --generate-session --api-id 123 --api-hash abc

# channels the account can read
telegram_get.py --list-channels --api-id 123 --api-hash abc --session-string "..."
```

### telegram_bot.py

Subscribers are authorised from a token file (`~/.config/telegram_bot/tokens.txt` by default; the systemd unit uses `/var/lib/news_bot/tokens.txt`).\
One entry per line, `chat_id:token` for a specific chat or `token:secret` for a shared token accepted from any chat;\
`#` starts a comment line:

```
# a specific chat
123456789:per-chat-secret
# shared token, accepted from any chat
token:shared-secret
```

An authorised chat is persisted by token hash in `~/.local/state/telegram_bot/authorized.json` (the unit uses `/var/lib/news_bot/authorized.json`), so a restart does not force re-authentication.\
Removing or changing a line revokes the subscription on the next broadcast.

| Flag | Env | Default |
|---|---|---|
| `--token` | `TELEGRAM_BOT_TOKEN` | — (required) |
| `--tokens-file` | `TELEGRAM_BOT_TOKENS_FILE` | `~/.config/telegram_bot/tokens.txt` |
| `--state-file` | `TELEGRAM_BOT_STATE_FILE` | `~/.local/state/telegram_bot/authorized.json` |
| `--listen-host` | `TELEGRAM_BOT_LISTEN_HOST` | `127.0.0.1` |
| `--listen-port` | `TELEGRAM_BOT_LISTEN_PORT` | `8787` |
| `--publish-token` | `TELEGRAM_BOT_PUBLISH_TOKEN` | — (generated at install) |
| `--api-base` | `TELEGRAM_BOT_API_BASE` | `https://api.telegram.org` |
| `--socks-proxy` | `TELEGRAM_BOT_SOCKS_PROXY` | SOCKS5 URL for the Bot API (`socks5://` or `socks5h://`) |
| `--poll-timeout` | `TELEGRAM_BOT_POLL_TIMEOUT` | `25` |
| `--language` | `TELEGRAM_BOT_LANGUAGE` | `en` (`en` or `ru`) |

`--language` localises only the bot's own prompts and confirmations; the summary text is whatever the LLM returns for `--llm-prompt` on the fetch side, so set that prompt in the target language.

`--publish-token` guards `/publish`. The Arch package generates a random value on first install and writes the same one to `/etc/news_bot.conf` and `/etc/telegram_get.conf`, so nothing has to be copied; an upgrade keeps the existing value (see [notes](notes.md#publish-token)).\
Without a token the endpoint still runs on loopback, but a non-loopback `--listen-host` is rejected. To rotate, set a new value in both files and restart both units.

## Usage

### Fetch messages

```bash
# last 12 hours, human-readable, boxed
telegram_get.py --api-id 123 --api-hash abc --session-string "..." \
    --chat @channel --human --frame

# last 3 days from several channels
telegram_get.py ... --chat @a @b -1001234567890 --offset-days 3

# an absolute range in a given timezone
telegram_get.py ... --chat @channel --start "2026-11-20-10:00" \
    --end "2026-11-25-18:00" --tz Europe/Moscow
```

Media markers are off by default (`--media no`). With `--media yes` every attachment is kept and tagged (`[photo]`, `[video]`, `[voice]`, `[document: name.pdf]`, `[poll: question]`, `[location]`, …); with `--media <type>` only that type is enabled. Pass several types comma-separated (`--media photo,video`) or repeat the flag.\
Types: `photo`, `video`, `video_note`, `gif`, `sticker`, `voice`, `audio`, `document`, `poll`, `location` (or `geo`), `venue`, `contact`, `dice`, `game`, `invoice`, `story`, `media`.\
The media itself is never downloaded; the marker is what `--llm-*` passes to the model, so it knows a message had an attachment without receiving the file.

### Summarise and broadcast

Run the bot, then fetch, summarise and publish:

```bash
telegram_bot.py --token "$TELEGRAM_BOT_TOKEN"

telegram_get.py --api-id 123 --api-hash abc --session-string "..." \
    --chat @channel --llm-prompt "Summarise the news" \
    --llm-endpoint https://api.openai.com/v1 --llm-model gpt-4o-mini \
    --llm-api-key "$OPENAI_KEY" \
    --bot-url http://127.0.0.1:8787/publish --bot-publish-token "$PUBLISH_TOKEN"
```

Without `--bot-url` the summary is printed to stdout instead of published.

### Publish directly

```bash
curl -X POST http://127.0.0.1:8787/publish \
     -H 'Content-Type: application/json' \
     -H 'X-Publish-Token: secret' \
     -d '{"text":"hello"}'
```

`GET /health` returns `{"ok": true, "worker": "alive"}` while the broadcast worker is\
running, and `503` with `{"ok": false, "worker": "dead"}` if it has stopped. Only HTTP\
`429` is treated as a rate limit and retried; a `402` payment error is not.
