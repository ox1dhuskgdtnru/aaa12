#!/usr/bin/env python3
"""
Telegram userbot emoji sender (MTProto / Telethon).

Every ~60 seconds, each account finds one of the configured target chats
it can access, then sends 🎰 / 🎲 alternately.

Supports:
  - config.json for targets/api_id/api_hash (non-sensitive)
  - session_storage.py for encrypted StringSession files (FERNET_KEY in .env)
  - Graceful SIGTERM/SIGINT shutdown
  - Per-cycle timeout (30s) to prevent hangs
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.errors import (
    ChannelPrivateError,
    ChatGuestSendForbiddenError,
    ChatRestrictedError,
    ChatWriteForbiddenError,
    FloodWaitError,
    PeerIdInvalidError,
    UserBannedInChannelError,
    UserDeactivatedBanError,
    UserDeactivatedError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.sessions import StringSession
from telethon.tl.types import InputMediaDice

DIR = Path(__file__).resolve().parent

COOLDOWN_SECONDS = 15
INTER_ACCOUNT_DELAY = 0.75
CYCLE_TIMEOUT = 30  # hard timeout per cycle (seconds)
EMOJIS = ("🎰", "🎲")

CHAT_INACCESSIBLE_ERRORS = (
    ChannelPrivateError,
    ChatGuestSendForbiddenError,
    ChatRestrictedError,
    ChatWriteForbiddenError,
    PeerIdInvalidError,
    UserBannedInChannelError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("emoji_sender")

# Глушим шум Telethon
logging.getLogger("telethon").setLevel(logging.ERROR)
logging.getLogger("telethon.network").setLevel(logging.ERROR)
logging.getLogger("telethon.client").setLevel(logging.ERROR)

# ── graceful shutdown ──
SHUTDOWN_REQUESTED = False


def _on_signal(signum: int, frame: Any) -> None:
    global SHUTDOWN_REQUESTED
    name = signal.Signals(signum).name
    log.info("Получен %s — завершаемся...", name)
    SHUTDOWN_REQUESTED = True


signal.signal(signal.SIGTERM, _on_signal)
signal.signal(signal.SIGINT, _on_signal)


# ── config loading ──

def load_config(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)

    app_id = cfg.get("api_id") or cfg.get("TELEGRAM_API_ID")
    app_hash = cfg.get("api_hash") or cfg.get("TELEGRAM_API_HASH")

    if not app_id:
        raise ValueError("Нужен api_id в config.json или TELEGRAM_API_ID в .env")
    if not app_hash or str(app_hash).strip() in ("your_api_hash_here", "CHANGE_ME"):
        raise ValueError("Нужен api_hash в config.json или TELEGRAM_API_HASH в .env")

    app_id = int(app_id)
    app_hash = str(app_hash).strip()

    # target_chats
    raw_targets = cfg.get("target_chats")
    if raw_targets is None and cfg.get("target_chat") is not None:
        raw_targets = [cfg["target_chat"]]
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ValueError("Нужен target_chats: [\"чат1\", \"чат2\"]")

    # sessions: from config OR from session_storage
    sessions = cfg.get("accounts") or cfg.get("bots")
    if not isinstance(sessions, list) or not sessions:
        # try session_storage
        try:
            from session_storage import SessionStorage
            storage = SessionStorage()
            sessions = storage.load_all()
            if not sessions:
                raise ValueError("Нет сессий: ни в config.json, ни в sessions/")
            log.info("Загружено %s зашифрованных сессий из sessions/", len(sessions))
        except ImportError:
            raise ValueError("Нужен список accounts в config.json или session_storage.py")

    for i, s in enumerate(sessions):
        if not isinstance(s, str) or not s.strip():
            raise ValueError(f"accounts[{i}] пустой")

    return {
        "api_id": app_id,
        "api_hash": app_hash,
        "target_chats": [parse_target_chat(t) for t in raw_targets],
        "accounts": [s.strip() for s in sessions],
    }


def parse_target_chat(raw: Any) -> int | str:
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    return text


def seconds_until_next_minute() -> float:
    return 60.0 - (time.time() % 60.0)


def chat_label(chat: int | str) -> str:
    return str(chat)


async def try_resolve_safe(client: TelegramClient, target: int | str) -> Any | None:
    """Return peer if account can see this chat, else None."""
    try:
        return await asyncio.wait_for(client.get_entity(target), timeout=10)
    except Exception:
        pass
    try:
        await asyncio.wait_for(client.get_dialogs(), timeout=15)
        return await asyncio.wait_for(client.get_entity(target), timeout=10)
    except Exception:
        return None


async def try_resolve_safe(client: TelegramClient, target: int | str) -> Any | None:
    """Return a peer if account can see this chat, else None. Has 10s timeout."""
    try:
        return await asyncio.wait_for(client.get_entity(target), timeout=10)
    except Exception:
        pass
    try:
        await asyncio.wait_for(client.get_dialogs(), timeout=15)
        return await asyncio.wait_for(client.get_entity(target), timeout=10)
    except Exception:
        return None


async def find_chat(
    client: TelegramClient,
    targets: list[int | str],
) -> tuple[Any, int | str] | None:
    """Pick the first target chat this account can access."""
    try:
        await asyncio.wait_for(client.get_dialogs(), timeout=15)
    except Exception:
        pass

    for target in targets:
        peer = await try_resolve_safe(client, target)
        if peer is not None:
            return peer, target
    return None


class AccountState:
    __slots__ = (
        "client", "label", "next_emoji_index",
        "cooldown_until", "peer", "chat",
    )

    def __init__(self, session: str, api_id: int, api_hash: str, index: int) -> None:
        try:
            parsed = StringSession(session)
        except ValueError as exc:
            raise ValueError(
                f"accounts[{index}]: битая StringSession — сделай заново через make_session.py"
            ) from exc
        self.client = TelegramClient(parsed, api_id, api_hash)
        self.label = "?"
        self.next_emoji_index = 0
        self.cooldown_until = 0.0
        self.peer: Any | None = None
        self.chat: int | str | None = None

    @property
    def emoji(self) -> str:
        return EMOJIS[self.next_emoji_index]

    def toggle_emoji(self) -> None:
        self.next_emoji_index = 1 - self.next_emoji_index

    def cooldown(self, seconds: float = COOLDOWN_SECONDS) -> None:
        self.cooldown_until = time.time() + seconds
        self.peer = None
        self.chat = None


async def connect_accounts(
    accounts: list[AccountState],
    targets: list[int | str],
) -> None:
    for acc in accounts:
        await acc.client.connect()
        if not await acc.client.is_user_authorized():
            raise RuntimeError(f"Сессия не авторизована (accounts)")

        me = await acc.client.get_me()
        acc.label = str(me.id)
        uname = f"@{me.username}" if me.username else "без username"
        log.info("%s | вошёл (%s)", acc.label, uname)

        found = await find_chat(acc.client, targets)
        if found is None:
            acc.cooldown()
            log.info("%s | нет доступных чатов из списка", acc.label)
        else:
            acc.peer, acc.chat = found
            log.info("%s | чат %s", acc.label, chat_label(acc.chat))


async def process_account(
    acc: AccountState,
    targets: list[int | str],
) -> None:
    now = time.time()
    if now < acc.cooldown_until:
        left = int(acc.cooldown_until - now)
        log.info("%s | пауза %sс", acc.label, left)
        return

    if acc.peer is None or acc.chat is None:
        found = await find_chat(acc.client, targets)
        if found is None:
            acc.cooldown()
            log.info("%s | чат не найден, пауза %sс", acc.label, COOLDOWN_SECONDS)
            return
        acc.peer, acc.chat = found
        log.info("%s | чат %s", acc.label, chat_label(acc.chat))

    emoji = acc.emoji
    try:
        await acc.client.send_file(acc.peer, InputMediaDice(emoji))
    except CHAT_INACCESSIBLE_ERRORS:
        acc.cooldown()
        log.info("%s | нет доступа к чату, пауза %sс", acc.label, COOLDOWN_SECONDS)
        return
    except ValueError:
        acc.cooldown()
        log.info("%s | чат пропал, пауза %sс", acc.label, COOLDOWN_SECONDS)
        return
    except (UserDeactivatedError, UserDeactivatedBanError):
        acc.cooldown()
        log.info("%s | аккаунт мёртв", acc.label)
        return
    except FloodWaitError as exc:
        wait = int(exc.seconds) + 1
        acc.cooldown(wait)
        log.info("%s | FloodWait %sс", acc.label, wait)
        return
    except Exception as exc:
        log.info("%s | ошибка: %s", acc.label, exc)
        return

    log.info("%s | %s → %s", acc.label, emoji, chat_label(acc.chat))
    acc.toggle_emoji()


async def run_cycle(
    accounts: list[AccountState],
    targets: list[int | str],
) -> None:
    for i, acc in enumerate(accounts):
        await process_account(acc, targets)
        if i < len(accounts) - 1:
            await asyncio.sleep(INTER_ACCOUNT_DELAY)


async def async_main(config_path: str) -> int:
    try:
        cfg = load_config(config_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        log.info("Конфиг: %s", exc)
        return 1

    targets: list[int | str] = cfg["target_chats"]
    try:
        accounts = [
            AccountState(session, cfg["api_id"], cfg["api_hash"], index=i)
            for i, session in enumerate(cfg["accounts"])
        ]
    except ValueError as exc:
        log.info("%s", exc)
        return 1

    try:
        await connect_accounts(accounts, targets)
    except Exception as exc:
        log.info("Старт не удался: %s", exc)
        for acc in accounts:
            await acc.client.disconnect()
        return 1

    log.info(
        "Старт | аккаунтов: %s | чаты: %s",
        len(accounts),
        ", ".join(chat_label(t) for t in targets),
    )

    try:
        while not SHUTDOWN_REQUESTED:
            sleep_for = seconds_until_next_minute()
            if sleep_for < 0.05:
                sleep_for += 60.0
            await asyncio.sleep(sleep_for)

            if SHUTDOWN_REQUESTED:
                break

            try:
                await asyncio.wait_for(
                    run_cycle(accounts, targets),
                    timeout=CYCLE_TIMEOUT,
                )
            except asyncio.TimeoutError:
                log.info("⚠️ Таймаут цикла (%sс) — пропускаем", CYCLE_TIMEOUT)
            except Exception as exc:
                log.info("Сбой цикла: %s", exc)
    finally:
        log.info("Отключаемся...")
        for acc in accounts:
            try:
                await acc.client.disconnect()
            except Exception:
                pass
        log.info("Пока!")


def main() -> int:
    parser = argparse.ArgumentParser(description="Emoji sender for Telegram userbots")
    parser.add_argument("config", nargs="?", default="config.json")
    args = parser.parse_args()
    return asyncio.run(async_main(args.config))


if __name__ == "__main__":
    sys.exit(main())