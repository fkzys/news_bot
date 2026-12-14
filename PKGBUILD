# Maintainer: fkzys <fkzys at proton dot me>

pkgname=news_bot
pkgver=$(sed -n '1p' "$startdir/VERSION")
pkgrel=1
pkgdesc="Telegram channel fetcher + LLM summariser and broadcast bot"
arch=('any')
url="https://github.com/fkzys/news_bot"
license=('AGPL-3.0-or-later')
depends=('python')
install=news_bot.install
backup=(
    'etc/news_bot.conf'
    'etc/telegram_get.conf'
)
source=()
sha256sums=()

package() {
    install -Dm755 "$startdir/bin/telegram_bot.py" \
        "$pkgdir/opt/news_bot/telegram_bot.py"
    install -Dm644 "$startdir/bin/proxy_support.py" \
        "$pkgdir/opt/news_bot/proxy_support.py"
    install -Dm755 "$startdir/bin/telegram_get.py" \
        "$pkgdir/opt/telegram_get/telegram_get.py"
    install -Dm644 "$startdir/bin/proxy_support.py" \
        "$pkgdir/opt/telegram_get/proxy_support.py"
    install -Dm644 "$startdir/requirements.txt" \
        "$pkgdir/opt/telegram_get/requirements.txt"

    install -Dm644 "$startdir/systemd/system/news_bot.service" \
        "$pkgdir/usr/lib/systemd/system/news_bot.service"
    install -Dm644 "$startdir/systemd/system/telegram_get@.service" \
        "$pkgdir/usr/lib/systemd/system/telegram_get@.service"
    install -Dm644 "$startdir/systemd/system/telegram_get-morning.timer" \
        "$pkgdir/usr/lib/systemd/system/telegram_get-morning.timer"
    install -Dm644 "$startdir/systemd/system/telegram_get-evening.timer" \
        "$pkgdir/usr/lib/systemd/system/telegram_get-evening.timer"

    install -Dm644 "$startdir/systemd/sysusers.d/news_bot.conf" \
        "$pkgdir/usr/lib/sysusers.d/news_bot.conf"

    install -Dm600 "$startdir/etc/news_bot.conf" "$pkgdir/etc/news_bot.conf"
    install -Dm600 "$startdir/etc/telegram_get.conf" "$pkgdir/etc/telegram_get.conf"
}
