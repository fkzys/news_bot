"""
 Copyright (C) 2026 fkzys <fkzys@proton.me>
                    https://github.com/fkzys/news_bot

 SPDX-License-Identifier: AGPL-3.0-or-later

 You should have received a copy of the GNU Affero General Public License
 along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import os
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = REPO_ROOT / "news_bot.install"
TOKEN_RE = re.compile(r"[0-9a-f]{64}")

BOT_KEY = "TELEGRAM_BOT_PUBLISH_TOKEN"
GET_KEY = "TELEGRAM_GET_BOT_PUBLISH_TOKEN"


def _value(path, key):
    match = re.search(rf"^{key}=(.*)$", path.read_text(), re.M)
    return match.group(1) if match else None


def test_version_file_is_the_package_version():
    version = (REPO_ROOT / "VERSION").read_text().strip()

    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    result = subprocess.run(
        ["bash", "-c", 'startdir=$1; source "$startdir/PKGBUILD"; echo "$pkgver"',
         "--", str(REPO_ROOT)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == version


def _provision(tmp_path, bot_text, get_text, func="post_install"):
    bot = tmp_path / "news_bot.conf"
    get = tmp_path / "telegram_get.conf"
    bot.write_text(bot_text)
    get.write_text(get_text)
    env = {
        **os.environ,
        "NEWS_BOT_BOT_CONF": str(bot),
        "NEWS_BOT_GET_CONF": str(get),
    }
    script = f'set -e\nsource "{INSTALL_SCRIPT}"\n{func}\n'
    subprocess.run(
        ["bash", "-c", script], env=env, check=True, capture_output=True, text=True
    )
    return bot, get


def test_provisions_a_matching_token(tmp_path):
    bot, get = _provision(
        tmp_path,
        "# bot\nTELEGRAM_BOT_TOKEN=\nTELEGRAM_BOT_PUBLISH_TOKEN=\n",
        "# get\nTELEGRAM_GET_BOT_PUBLISH_TOKEN=\n",
    )
    bot_token = _value(bot, BOT_KEY)
    assert TOKEN_RE.fullmatch(bot_token)
    assert bot_token == _value(get, GET_KEY)
    assert oct(bot.stat().st_mode & 0o777) == "0o600"
    assert oct(get.stat().st_mode & 0o777) == "0o600"


def test_is_idempotent(tmp_path):
    bot, get = _provision(
        tmp_path, f"{BOT_KEY}=\n", f"{GET_KEY}=\n"
    )
    first = _value(bot, BOT_KEY)
    bot, get = _provision(tmp_path, bot.read_text(), get.read_text())
    assert _value(bot, BOT_KEY) == first
    assert _value(get, GET_KEY) == first


def test_preserves_existing_token(tmp_path):
    bot, get = _provision(
        tmp_path, f"{BOT_KEY}=keepme\n", f"{GET_KEY}=\n"
    )
    assert _value(bot, BOT_KEY) == "keepme"
    assert _value(get, GET_KEY) == "keepme"


def test_syncs_mismatched_tokens(tmp_path):
    bot, get = _provision(
        tmp_path, f"{BOT_KEY}=frombot\n", f"{GET_KEY}=fromget\n"
    )
    assert _value(bot, BOT_KEY) == "frombot"
    assert _value(get, GET_KEY) == "frombot"


def test_appends_when_key_absent(tmp_path):
    bot, get = _provision(
        tmp_path, "TELEGRAM_BOT_TOKEN=\n", "TELEGRAM_GET_API_HASH=\n"
    )
    bot_token = _value(bot, BOT_KEY)
    assert TOKEN_RE.fullmatch(bot_token)
    assert _value(get, GET_KEY) == bot_token


def test_missing_file_is_not_created(tmp_path):
    bot = tmp_path / "news_bot.conf"
    bot.write_text(f"{BOT_KEY}=\n")
    missing = tmp_path / "absent.conf"
    env = {
        **os.environ,
        "NEWS_BOT_BOT_CONF": str(bot),
        "NEWS_BOT_GET_CONF": str(missing),
    }
    subprocess.run(
        ["bash", "-c", f'set -e\nsource "{INSTALL_SCRIPT}"\npost_install\n'],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert TOKEN_RE.fullmatch(_value(bot, BOT_KEY))
    assert not missing.exists()
