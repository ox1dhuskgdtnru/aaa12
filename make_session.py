#!/usr/bin/env python3
"""
Логин → печать StringSession → запись в config.json.

- Повторный вход в тот же аккаунт: старая сессия ЗАМЕНЯЕТСЯ (не дублируется).
- Битые/мертвые сессии при старте вычищаются.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession

DIR = Path(__file__).resolve().parent
CONFIG_PATH = DIR / "config.json"


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Не смог прочитать {CONFIG_PATH}: {exc}")
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def ensure_targets(cfg: dict) -> list:
    targets = cfg.get("target_chats")
    if isinstance(targets, list) and targets:
        return targets
    if cfg.get("target_chat"):
        return [cfg["target_chat"]]
    return ["-1000000000000"]


async def session_user_id(
    session_str: str,
    api_id: int,
    api_hash: str,
) -> int | None:
    """Вернуть user_id по сессии или None, если сессия мёртвая/битая."""
    try:
        StringSession(session_str)
    except ValueError:
        return None

    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return None
        me = await client.get_me()
        return int(me.id) if me else None
    except Exception:
        return None
    finally:
        await client.disconnect()


async def purge_and_index(
    accounts: list[str],
    api_id: int,
    api_hash: str,
) -> tuple[list[str], dict[int, int]]:
    """
    Убрать битые сессии.
    Вернуть (живые_сессии, {user_id: index}).
    Если один user_id встречается несколько раз — оставить последнюю.
    """
    alive: list[str] = []
    by_id: dict[int, int] = {}

    for session_str in accounts:
        uid = await session_user_id(session_str, api_id, api_hash)
        if uid is None:
            print("  удалена битая/мёртвая сессия")
            continue
        if uid in by_id:
            old_idx = by_id[uid]
            print(f"  дубликат id={uid} — убираю старую")
            alive[old_idx] = session_str
            # rebuild indices after replace-in-place is fine; index stays
        else:
            by_id[uid] = len(alive)
            alive.append(session_str)
            print(f"  ок id={uid}")

    return alive, by_id


async def login_one(api_id: int, api_hash: str) -> tuple[str, int, str | None]:
    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.start()
    me = await client.get_me()
    session_str = client.session.save()
    await client.disconnect()
    return session_str, int(me.id), me.username


def upsert_session(
    accounts: list[str],
    by_id: dict[int, int],
    session_str: str,
    user_id: int,
) -> str:
    """Заменить сессию того же user_id или добавить новую. Вернуть действие."""
    if user_id in by_id:
        accounts[by_id[user_id]] = session_str
        return "заменена старая"
    by_id[user_id] = len(accounts)
    accounts.append(session_str)
    return "добавлена новая"


async def async_main() -> None:
    cfg = load_config()

    print(f"Файл: {CONFIG_PATH}\n")

    if cfg.get("api_id") and cfg.get("api_hash"):
        print(f"В конфиге api_id={cfg['api_id']}")
        use = input("Использовать? [Y/n]: ").strip().lower()
        if use in ("", "y", "yes", "д", "да"):
            api_id = int(cfg["api_id"])
            api_hash = str(cfg["api_hash"]).strip()
        else:
            api_id = int(input("api_id: ").strip())
            api_hash = input("api_hash: ").strip()
    else:
        print("api_id / api_hash с https://my.telegram.org\n")
        api_id = int(input("api_id: ").strip())
        api_hash = input("api_hash: ").strip()

    if api_id in (0, 12345678) or api_hash in ("your_api_hash_here", "CHANGE_ME"):
        print("Сначала подставь РЕАЛЬНЫЕ api_id / api_hash (не заглушки).")
        return

    raw_accounts: list[str] = list(cfg.get("accounts") or cfg.get("bots") or [])
    targets = ensure_targets(cfg)

    print(f"\nЧистка старых сессий ({len(raw_accounts)} шт.)...")
    accounts, by_id = await purge_and_index(raw_accounts, api_id, api_hash)
    print(f"Живых уникальных: {len(accounts)}\n")

    cfg = {
        "api_id": api_id,
        "api_hash": api_hash,
        "target_chats": targets,
        "accounts": accounts,
    }
    save_config(cfg)

    n = 1
    while True:
        print(f"--- Аккаунт #{n}: телефон / код ---")
        try:
            session_str, user_id, username = await login_one(api_id, api_hash)
        except Exception as exc:  # noqa: BLE001
            print(f"Логин не удался: {exc}")
            again = input("Повторить? [Y/n]: ").strip().lower()
            if again in ("", "y", "yes", "д", "да"):
                continue
            break

        action = upsert_session(accounts, by_id, session_str, user_id)

        print()
        print("=" * 60)
        print(f"OK id={user_id} @{username or '-'} — {action}")
        print(session_str)
        print("=" * 60)

        cfg["accounts"] = accounts
        save_config(cfg)
        print(f"Сохранено. Всего сессий: {len(accounts)}\n")

        more = input("Ещё аккаунт? [y/N]: ").strip().lower()
        if more not in ("y", "yes", "д", "да"):
            break
        n += 1

    print(f"\nГотово: {len(accounts)} сессий → {CONFIG_PATH}")


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        print("\nПрервано. Уже сохранённое в файле осталось.")
        sys.exit(1)


if __name__ == "__main__":
    main()
