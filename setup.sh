#!/usr/bin/env bash
# setup.sh — one-shot setup for emoji sender userbot
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

echo "=== Установка emoji-sender ==="

# 1. venv
if [ ! -d .venv ]; then
    echo "→ Создаю .venv..."
    python3 -m venv .venv
fi
source .venv/bin/activate

# 2. deps
echo "→ pip install..."
pip install -q -r requirements.txt

# 3. .env
if [ ! -f .env ]; then
    echo "→ Генерирую FERNET_KEY..."
    FERNET_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
    cat > .env <<EOF
# API credentials for Telegram (my.telegram.org)
TELEGRAM_API_ID=
TELEGRAM_API_HASH=

# Fernet encryption key (auto-generated)
FERNET_KEY=${FERNET_KEY}
EOF
    chmod 600 .env
    echo "   Создан .env — впиши TELEGRAM_API_ID и TELEGRAM_API_HASH"
fi

# 4. sessions dir
mkdir -p sessions
chmod 700 sessions

# 5. systemd
echo ""
echo "=== Готово ==="
echo ""
echo "Дальше:"
echo "  1. Впиши TELEGRAM_API_ID / TELEGRAM_API_HASH в .env"
echo "  2. python3 make_session.py  (добавить аккаунты)"
echo "  3. sudo cp emoji-sender.service /etc/systemd/system/"
echo "  4. sudo systemctl daemon-reload"
echo "  5. sudo systemctl enable --now emoji-sender"
echo "  6. journalctl -u emoji-sender -f  (смотреть логи)"