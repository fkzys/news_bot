# Tests

Three suites, all `pytest`-based:

| File | Covers |
|---|---|
| `tests/test_telegram_get.py` | `telegram_get.py` — CLI validation, time ranges, LLM fallback/parallel, rate-limit retry bounds (`429` only, `402` not retried), bot publishing |
| `tests/test_telegram_bot.py` | `telegram_bot.py` — token auth (incl. shared tokens), broadcast, network-error retry/give-up, worker survival, `/health` worker state, concurrent state saves, publish endpoint, listen-host guard |
| `tests/test_install_script.py` | `news_bot.install` — publish-token provisioning (generate, preserve, sync) |

## Running

```bash
make test
# or
python3 -m pytest tests/ -v
```

## Requirements

Python, `pytest`, and `telethon` (imported by `telegram_get.py`; the suite is skipped without it). The bot suite is stdlib-only. No network access is\
needed — the suites spin up local HTTP servers and fake Telegram APIs. The install-script suite additionally needs `bash` and coreutils.

## Design

- The scripts are loaded as standalone modules via `importlib` from `bin/`, so the tests exercise the shipped files rather than a copy.
- `test_telegram_get.py` runs an in-process fake LLM server to drive the fallback/parallel candidate logic and asserts the exact request payloads.
- `test_telegram_bot.py` drives the bot with a fake Telegram API and a real `ThreadingHTTPServer` for the `/publish` endpoint. It also simulates `TelegramNetworkError` to check retry/give-up and that the broadcast worker survives a failing task.
- `test_install_script.py` sources `news_bot.install` with the config paths overridden, then checks the token is 64 hex chars, identical in both files, preserved on a re-run and never written to a missing file.

## CI

`.github/workflows/ci.yml` runs `make test` on every change under `bin/`, `tests/`, the `Makefile` or the workflow itself.
