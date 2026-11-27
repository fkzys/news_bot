# Tests

Two suites, both `pytest`-based:

| File | Covers |
|---|---|
| `tests/test_telegram_get.py` | `telegram_get.py` — CLI validation, time ranges, LLM fallback/parallel, bot publishing |
| `tests/test_telegram_bot.py` | `telegram_bot.py` — token auth (incl. shared tokens), broadcast, publish endpoint |

## Running

```bash
make test
# or
python3 -m pytest tests/ -v
```

## Requirements

Python, `pytest`, and `telethon` (imported by `telegram_get.py`; the suite is skipped without it). The bot suite is stdlib-only. No network access is\
needed — the suites spin up local HTTP servers and fake Telegram APIs.

## Design

- The scripts are loaded as standalone modules via `importlib` from `bin/`, so the tests exercise the shipped files rather than a copy.
- `test_telegram_get.py` runs an in-process fake LLM server to drive the fallback/parallel candidate logic and asserts the exact request payloads.
- `test_telegram_bot.py` drives the bot with a fake Telegram API and a real `ThreadingHTTPServer` for the `/publish` endpoint.

## CI

`.github/workflows/ci.yml` runs `make test` on every change under `bin/`, `tests/`, the `Makefile` or the workflow itself.
