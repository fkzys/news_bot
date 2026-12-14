# news_bot

Two command-line tools:

- `telegram_get.py` fetches messages from Telegram channels, optionally summarises them with an LLM, and prints or publishes the result.
- `telegram_bot.py` long-polls the Bot API, authorises subscribers from a token file, and broadcasts whatever it is told to publish.

## Quick start

Generate a session string once:

```bash
telegram_get.py --generate-session --api-id 123 --api-hash abc
```

List the channels the account can read:

```bash
telegram_get.py --list-channels --api-id 123 --api-hash abc --session-string "..."
```

Fetch the last 12 hours:

```bash
telegram_get.py --api-id 123 --api-hash abc --session-string "..." --chat @channel
```

Run the bot, with a token file in place (see [Tokens](#tokens)):

```bash
telegram_bot.py --token "$TELEGRAM_BOT_TOKEN"
```

Fetch, summarise, and publish:

```bash
telegram_get.py --api-id 123 --api-hash abc --session-string "..." \
    --chat @channel --llm-prompt "Summarise the news" \
    --llm-endpoint https://api.openai.com/v1 --llm-model gpt-4o-mini \
    --llm-api-key "$OPENAI_KEY" \
    --bot-url http://127.0.0.1:8787/publish --bot-publish-token "$PUBLISH_TOKEN"
```

Without `--bot-url`, the summary goes to stdout.

## Configuration

Every flag has an environment-variable equivalent: `TELEGRAM_GET_*` for `telegram_get.py`, `TELEGRAM_BOT_*` for `telegram_bot.py`. A command-line flag overrides its environment variable. Boolean flags accept `1`, `true`, `yes`, or `on`.

Under systemd the units load secrets from `EnvironmentFile`s (mode 600): `/etc/telegram_get.conf` and `/etc/news_bot.conf`. Under Podman they live in `/opt/news_bot/config/` or `~/.config/news_bot/`.

`--chat`, `--llm-endpoint`, `--llm-model`, and `--llm-api-key` are repeatable. Their environment variables take a comma-separated list; flags add to that list.

`--llm-endpoint` and `--llm-model` also accept `[..]` groups. A group pairs with one group on the other side, so `--llm-endpoint "[a,b],c" --llm-model "m1,m2"` sends `m1` to `a` and `b`, and `m2` to `c`; writing `--llm-model "[m1,m2],m3"` against `--llm-endpoint "a,b"` is equivalent. Unbracketed values are groups of one and group counts must match. A bracketed group of several values is a unit that receives every group on the other side, and one model still covers every endpoint; one endpoint with several unbracketed models stays an error, so use `--llm-all-models` for that. `--llm-all-models` ignores grouping and builds the Cartesian product. Paired candidates keep the order they were written in; `--llm-priority` only reorders `--llm-all-models`.

A model entry may be a JSON object that sets its thinking level: `--llm-model '[{"model": "gpt-5", "effort": "high"}, "gpt-5-mini"]'`. `effort` is sent as `reasoning_effort` in the chat completions request; `--llm-effort` / `TELEGRAM_GET_LLM_EFFORT` sets the default for models that do not specify one, and `"effort": ""` opts a single model out of that default.

For a multi-line prompt, point `--llm-prompt-file` / `TELEGRAM_GET_LLM_PROMPT_FILE` at a file. The file is read verbatim; `--llm-prompt` wins when both are set.

Both binaries accept `--socks-proxy` / `TELEGRAM_*_SOCKS_PROXY` for outbound traffic. On the fetch side it covers Telethon and LLM HTTP calls; on the bot side it covers the Bot API. Use `socks5h://` to resolve names at the proxy and `socks5://` to resolve locally; loopback destinations connect directly.

In a rootless Podman pod, a SOCKS proxy listening on the host's loopback is not reachable at `127.0.0.1`: add `Network=pasta:--map-host-loopback,169.254.1.3` to the rootless pod and use `169.254.1.3:<port>` in the proxy URL.

## CLI

### telegram_get.py

| Flag | Env | Description |
|---|---|---|
| `--api-id` | `TELEGRAM_GET_API_ID` | Telegram API ID (required) |
| `--api-hash` | `TELEGRAM_GET_API_HASH` | Telegram API hash (required) |
| `--session-string` | `TELEGRAM_GET_SESSION_STRING` | Telethon `StringSession`; not needed with `--generate-session` |
| `--chat` | `TELEGRAM_GET_CHAT` | Channels (comma- or space-separated, repeatable) |
| `--tz` | `TELEGRAM_GET_TZ` | Timezone for `--start`/`--end` (default `UTC`) |
| `--socks-proxy` | `TELEGRAM_GET_SOCKS_PROXY` | SOCKS5 URL for Telethon and LLM HTTP (`socks5://` or `socks5h://`) |
| `--start` / `--end` | `TELEGRAM_GET_START` / `TELEGRAM_GET_END` | Absolute range |
| `--offset-days` … `--offset-seconds` | `TELEGRAM_GET_OFFSET_*` | Relative window (default `0`) |
| `--human` / `--frame` | `TELEGRAM_GET_HUMAN` / `TELEGRAM_GET_FRAME` | Output style |
| `--media` | `TELEGRAM_GET_MEDIA` | `no` (default), `yes`, or comma-separated media types; a type enables only itself |
| `--generate-session` / `--list-channels` | `TELEGRAM_GET_GENERATE_SESSION` / `TELEGRAM_GET_LIST_CHANNELS` | One-shot modes |
| `--llm-endpoint` | `TELEGRAM_GET_LLM_ENDPOINT` | Endpoint(s), comma-separated; `[..]` groups pair with model groups |
| `--llm-model` | `TELEGRAM_GET_LLM_MODEL` | Model(s), comma-separated; one model is reused for all endpoints, otherwise the Nth model pairs with the Nth endpoint; `[..]` groups pair with endpoint groups; `{"model": ..., "effort": ...}` sets a thinking level |
| `--llm-all-models` | `TELEGRAM_GET_LLM_ALL_MODELS` | Try every model on every endpoint instead of pairing models with endpoints |
| `--llm-effort` | `TELEGRAM_GET_LLM_EFFORT` | Default thinking level sent as `reasoning_effort` (e.g. `low`, `medium`, `high`); per-model `effort` wins |
| `--llm-prompt` | `TELEGRAM_GET_LLM_PROMPT` | System prompt; the fetched messages are the user message |
| `--llm-prompt-file` | `TELEGRAM_GET_LLM_PROMPT_FILE` | Path to a prompt file (multi-line/formatting); used when `--llm-prompt` is empty |
| `--llm-api-key` | `TELEGRAM_GET_LLM_KEY` | Bearer token(s); one key is reused for all endpoints, otherwise the Nth key pairs with the Nth endpoint |
| `--llm-mode` | `TELEGRAM_GET_LLM_MODE` | `fallback` (default) or `parallel` |
| `--llm-priority` | `TELEGRAM_GET_LLM_PRIORITY` | `model` (default) or `endpoint`; only used with `--llm-all-models` |
| `--llm-retries` | `TELEGRAM_GET_LLM_RETRIES` | Retries after `429`, timeout, or empty answer (default `6`, `0` disables) |
| `--llm-retry-delay` | `TELEGRAM_GET_LLM_RETRY_DELAY` | Initial backoff in seconds, doubled each retry up to 60 (default `5`) |
| `--llm-timeout` | `TELEGRAM_GET_LLM_TIMEOUT` | Per-request timeout in seconds (default `120`) |
| `--bot-url` | `TELEGRAM_GET_BOT_URL` | Publish endpoint of `telegram_bot.py`; requires LLM mode |
| `--bot-publish-token` | `TELEGRAM_GET_BOT_PUBLISH_TOKEN` | `X-Publish-Token` for that endpoint |

#### Time range

The default window is the last 12 hours. `--offset-days`, `--offset-hours`, `--offset-minutes`, and `--offset-seconds` replace that default and can be combined.

`--start` and `--end` accept `YYYY-MM-DD-HH:MM` or `YYYY-MM-DD HH:MM` in `--tz` (seconds optional). If `--end` is omitted it defaults to now; if `--start` is omitted it defaults to the offset window before `--end`.

#### Media

`--media no` is the default and drops messages that contain only media. `--media yes` keeps every attachment and adds a marker such as `[photo]`, `[video]`, `[voice]`, `[document: name.pdf]`, `[poll: question]`, or `[location]`.

`--media <type>` enables only that type; pass several comma-separated (`--media photo,video`) or repeat the flag. Types: `photo`, `video`, `video_note`, `gif`, `sticker`, `voice`, `audio`, `document`, `poll`, `location` (or `geo`), `venue`, `contact`, `dice`, `game`, `invoice`, `story`, `media`.

Media is never downloaded. The marker is what the LLM receives, so it knows a message had an attachment without receiving the file.

#### LLM

LLM mode is enabled by any `--llm-*` option. It requires an endpoint, a model, a prompt, and an API key; the fetched messages are sent as the user message.

Endpoints, models, and keys pair by position: one value is reused for every endpoint, otherwise the Nth value goes with the Nth endpoint. `--llm-all-models` tries every model on every endpoint; `--llm-priority` then chooses whether errors move to the next model or the next endpoint first.

Wrap values in `[..]` to pair groups instead of single values. A group pairs with one group on the other side, and any unbracketed value is a group of one:

```
--llm-endpoint "[a,b],c"     --llm-model "m1,m2"        # m1 on a and b, m2 on c
--llm-endpoint "a,b"         --llm-model "[m1,m2],m3"   # m1 and m2 on a, m3 on b
--llm-endpoint "[a,b],c"     --llm-model "m1,[m2,m3]"   # m1 on a and b, m2 and m3 on c
```

Group counts must match. A bracketed group of several values is a unit that receives every group on the other side, so `--llm-model m` still covers every endpoint while `--llm-endpoint "[a,b]" --llm-model "m1,m2"` tries both models on both endpoints. Without brackets, one endpoint with several models is still an error; use `--llm-all-models` instead. Paired candidates are tried in the order they were written; `--llm-priority` only reorders `--llm-all-models`, which ignores grouping and builds the Cartesian product. API keys are unaffected: one key covers all endpoints, otherwise the Nth key still pairs with the Nth endpoint, so a multi-provider list needs one key per provider. Quoted values only guard commas inside a JSON object, so a comma in a quoted name inside a group (`["a,b"]`) still splits it — avoid commas in grouped names.

Model entries may be JSON objects with a `"model"` and an optional `"effort"`: `'[{"model": "gpt-5", "effort": "high"}, "gpt-5-mini"]'`. `effort` is sent as `reasoning_effort` (an OpenAI-compatible field that providers pass through or reject as bad input). `--llm-effort` sets the default for plain entries, and `"effort": ""` turns it off for one model. Quotes are JSON syntax: a double-quoted member is decoded as a JSON string, while single quotes are ordinary characters.

`--llm-mode fallback` tries candidates one by one. `--llm-mode parallel` queries all of them at once and takes the first answer. HTTP `429` and transient timeouts are retried with exponential backoff (`--llm-retry-delay`, capped at 60 s) up to `--llm-retries` (default `6`). Only HTTP `429` is treated as a rate limit; a `402` payment error is not.

An empty answer (HTTP `200` with blank or missing content) is not accepted: fallback moves on to the next model or endpoint, parallel ignores it and waits for another candidate, and the last candidate is retried like a timeout.

#### Bot delivery

`--bot-url` posts the LLM answer to `telegram_bot.py`; `--bot-publish-token` sets the `X-Publish-Token` header. Without `--bot-url`, the answer is printed to stdout. The bot must be running and its publish token must match.

### telegram_bot.py

#### Tokens

Subscribers are authorised from a token file (`~/.config/telegram_bot/tokens.txt` by default; the systemd unit uses `/var/lib/news_bot/tokens.txt`). One entry per line:

```
# a specific chat
123456789:per-chat-secret
# shared token, accepted from any chat
token:shared-secret
```

`#` starts a comment line. Authorised chats are persisted by token hash in `~/.local/state/telegram_bot/authorized.json` (the unit uses `/var/lib/news_bot/authorized.json`), so a restart does not force re-authentication. Removing or changing a line revokes the subscription on the next broadcast.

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

#### Publish endpoint

`POST /publish` accepts `{"text": "..."}` and returns `202` when the text is queued:

```bash
curl -X POST http://127.0.0.1:8787/publish \
     -H 'Content-Type: application/json' \
     -H 'X-Publish-Token: secret' \
     -d '{"text":"hello"}'
```

`GET /health` returns `{"ok": true, "worker": "alive"}` while the broadcast worker is running, and `503` with `{"ok": false, "worker": "dead"}` if it has stopped.

`--publish-token` guards `/publish`. The Arch package generates a random value on first install and writes the same one to `/etc/news_bot.conf` and `/etc/telegram_get.conf`, so nothing has to be copied; an upgrade keeps the existing value (see [notes](notes.md#publish-token)). Without a token the endpoint still runs on loopback, but a non-loopback `--listen-host` is rejected. To rotate, set a new value in both files and restart both units.

#### Language

`--language` localises only the bot's own prompts and confirmations. The summary text is whatever the LLM returns for `--llm-prompt` on the fetch side, so set that prompt in the target language.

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

### Summarise and broadcast

Run the bot, then fetch, summarise, and publish:

```bash
telegram_bot.py --token "$TELEGRAM_BOT_TOKEN"

telegram_get.py --api-id 123 --api-hash abc --session-string "..." \
    --chat @channel --llm-prompt "Summarise the news" \
    --llm-endpoint https://api.openai.com/v1 --llm-model gpt-4o-mini \
    --llm-api-key "$OPENAI_KEY" \
    --bot-url http://127.0.0.1:8787/publish --bot-publish-token "$PUBLISH_TOKEN"
```

Two endpoints, a strong model with a high thinking level on the first and a cheap fallback on the second. Each provider gets its own key:

```bash
telegram_get.py ... --chat @channel --llm-prompt "Summarise the news" \
    --llm-endpoint https://api.openai.com/v1 --llm-endpoint https://openrouter.ai/api/v1 \
    --llm-model '{"model": "gpt-5", "effort": "high"},deepseek/deepseek-chat' \
    --llm-api-key "$OPENAI_KEY" --llm-api-key "$OPENROUTER_KEY"
```

### Publish directly

```bash
curl -X POST http://127.0.0.1:8787/publish \
     -H 'Content-Type: application/json' \
     -H 'X-Publish-Token: secret' \
     -d '{"text":"hello"}'
```
