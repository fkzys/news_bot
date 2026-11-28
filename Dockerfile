# syntax=docker/dockerfile:1
FROM python:3.14-alpine

LABEL org.opencontainers.image.source="https://github.com/fkzys/news_bot" \
      org.opencontainers.image.description="Telegram channel fetcher + LLM summariser and broadcast bot" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

# Unbuffered logs; state paths are baked so the quadlet needs no args.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TELEGRAM_BOT_TOKENS_FILE=/app/state/tokens.txt \
    TELEGRAM_BOT_STATE_FILE=/app/state/authorized.json

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY bin/telegram_bot.py bin/telegram_get.py bin/proxy_support.py ./
COPY docker-entrypoint.sh ./
COPY LICENSE ./
RUN chmod 0755 telegram_bot.py telegram_get.py docker-entrypoint.sh

# Non-root runtime user; the state bind mount is chowned to it with :U.
RUN addgroup -S -g 10001 news_bot \
    && adduser -S -u 10001 -G news_bot -h /app -s /sbin/nologin news_bot \
    && mkdir -p /app/state \
    && chown -R news_bot:news_bot /app

USER news_bot
VOLUME ["/app/state"]
EXPOSE 8787

ENTRYPOINT ["/app/docker-entrypoint.sh", "python"]
CMD ["/app/telegram_bot.py"]
