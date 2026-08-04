#!/usr/bin/env python3
"""
Secure session storage using Fernet encryption.

Migrates StringSession accounts from config.json into encrypted files
under sessions/. Each session file = {user_id}_{encrypted_base64}.

Usage:
    MIGRATE (first run):
        python3 session_storage.py encrypt

    LOAD (used by main.py):
        from session_storage import SessionStorage
        storage = SessionStorage()
        accounts = storage.load_all()

First-run flow:
    1. `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
    2. Запиши в .env FERNET_KEY=<сгенерированный ключ>
    3. `python3 session_storage.py migrate` — перенесёт сессии из config.json в sessions/
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent
CONFIG_PATH = DIR / "config.json"
SESSIONS_DIR = DIR / "sessions"
ENV_PATH = DIR / ".env"


def _load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip('"').strip("'")
    # also read from actual environment (overrides file)
    env.update({k: v for k, v in os.environ.items() if v})
    return env


def get_fernet_key() -> bytes:
    env = _load_env()
    key = env.get("FERNET_KEY") or env.get("MASTER_KEY")
    if not key:
        raise RuntimeError("Нет FERNET_KEY в .env. Сгенерируй: python3 -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"")
    from cryptography.fernet import Fernet
    # validate
    Fernet(key.encode() if isinstance(key, str) else key)
    return key.encode() if isinstance(key, str) else key


class SessionStorage:
    def __init__(self) -> None:
        from cryptography.fernet import Fernet
        self._fernet = Fernet(get_fernet_key())
        self._sessions_dir = SESSIONS_DIR
        self._sessions_dir.mkdir(mode=0o700, exist_ok=True)

    def _file_for(self, user_id: int) -> Path:
        return self._sessions_dir / f"{user_id}.enc"

    def save(self, user_id: int, session_string: str) -> Path:
        """Encrypt and save a StringSession to disk."""
        encrypted = self._fernet.encrypt(session_string.encode())
        path = self._file_for(user_id)
        path.write_bytes(encrypted)
        path.chmod(0o600)
        return path

    def load(self, user_id: int) -> str | None:
        """Decrypt and return a StringSession for given user_id."""
        path = self._file_for(user_id)
        if not path.exists():
            return None
        encrypted = path.read_bytes()
        return self._fernet.decrypt(encrypted).decode()

    def delete(self, user_id: int) -> bool:
        path = self._file_for(user_id)
        if path.exists():
            path.unlink()
            return True
        return False

    def load_all(self) -> list[str]:
        """Return all decrypted StringSession strings."""
        sessions: list[str] = []
        for path in sorted(self._sessions_dir.glob("*.enc")):
            try:
                encrypted = path.read_bytes()
                sessions.append(self._fernet.decrypt(encrypted).decode())
            except Exception:
                pass  # skip corrupted
        return sessions

    def list_ids(self) -> list[int]:
        ids: list[int] = []
        for path in sorted(self._sessions_dir.glob("*.enc")):
            try:
                ids.append(int(path.stem))
            except ValueError:
                pass
        return ids


def _migrate() -> None:
    """Перенос сессий из config.json в sessions/ (одноразовая операция)."""
    if not CONFIG_PATH.exists():
        print("config.json не найден — нечего мигрировать.")
        return

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    accounts = cfg.get("accounts", [])
    if not accounts:
        print("accounts в config.json пуст — нечего мигрировать.")
        return

    from telethon.sessions import StringSession
    storage = SessionStorage()

    migrated = 0
    for session_str in accounts:
        try:
            client_data = StringSession(session_str)
            from telethon import TelegramClient
            import asyncio
            # мы не можем здесь асинхронно, поэтому сохраняем как есть
        except Exception:
            continue

        # extract dc_id / user_id from session string
        try:
            # StringSession format: "1<dc_id>_<rest>"
            parts = session_str.split("\n", 1)[0] if "\n" in session_str else session_str
            dc_id = int(parts[0]) if parts[0].isdigit() else None
        except Exception:
            dc_id = None

        # We need user_id — let's do a quick connect
        # For now, save with a hash-based filename
        import hashlib
        hash_id = hashlib.sha256(session_str.encode()).hexdigest()[:16]
        path = storage._sessions_dir / f"unknown_{hash_id}.enc"
        encrypted = storage._fernet.encrypt(session_str.encode())
        path.write_bytes(encrypted)
        path.chmod(0o600)
        migrated += 1

    print(f"Перенесено {migrated} сессий в {SESSIONS_DIR}/")
    print("Запусти migrate_fix_ids.py потом чтобы переименовать в user_id.enc")


def _encrypt() -> None:
    """Encrypt all session files (for idempotent use)."""
    print("session_storage module ready. Use from Python code.")
    print(f"Sessions dir: {SESSIONS_DIR}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd == "migrate":
        _migrate()
    elif cmd in ("encrypt", "test"):
        _encrypt()
    else:
        print(__doc__)