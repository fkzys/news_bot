#!/bin/sh
# telegram_bot.py refuses to start without a tokens file. Create it 0600 if the
# volume is empty, then hand off to the command in CMD / the quadlet Exec.
set -eu

tokens="${TELEGRAM_BOT_TOKENS_FILE:-/app/state/tokens.txt}"
if [ ! -e "$tokens" ]; then
    umask 077
    : > "$tokens"
fi

exec "$@"
