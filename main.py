#!/usr/bin/env python3
"""
Telegram userbot emoji sender (MTProto / Telethon).

Every ~60 seconds, each account finds one of the configured target chats
it can access, then sends 🎰 / 🎲 alternately.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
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

COOLDOWN_SECONDS = 15
INTER_ACCOUNT_DELAY = 0.75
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

# Глушим шум Telethon (Got difference for channel ...)
logging.getLogger("telethon").setLevel(logging.ERROR)
logging.getLogger("telethon.network").setLevel(logging.ERROR)
logging.getLogger("telethon.client").setLevel(logging.ERROR)


def load_config(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)

    if "api_id" not in cfg:
        raise ValueError("Нужен api_id (my.telegram.org)")
    if "api_hash" not in cfg or not str(cfg["api_hash"]).strip():
        raise ValueError("Нужен api_hash (my.telegram.org)")
    if str(cfg.get("api_hash", "")).strip() in ("your_api_hash_here", "CHANGE_ME"):
        raise ValueError("Подставь реальный api_hash в config.json")
    if int(cfg["api_id"]) in (0, 12345678):
        raise ValueError("Подставь реальный api_id в config.json")

    # target_chats: [id1, id2]  или старый ключ target_chat
    raw_targets = cfg.get("target_chats")
    if raw_targets is None and cfg.get("target_chat") is not None:
        raw_targets = [cfg["target_chat"]]
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ValueError("Нужен target_chats: [\"чат1\", \"чат2\"]")

    sessions = cfg.get("accounts") or cfg.get("bots")
    if not isinstance(sessions, list) or not sessions:
        raise ValueError("Нужен список accounts с StringSession")
    for i, session in enumerate(sessions):
        if not isinstance(session, str) or not session.strip():
            raise ValueError(f"accounts[{i}] пустой")

    cfg["api_id"] = int(cfg["api_id"])
    cfg["api_hash"] = str(cfg["api_hash"]).strip()
    cfg["accounts"] = [s.strip() for s in sessions]
    cfg["target_chats"] = [parse_target_chat(t) for t in raw_targets]
    return cfg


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
        return await client.get_entity(target)
    except Exception:
        pass
    try:
        await client.get_dialogs()
        return await client.get_entity(target)
    except Exception:
        return None


async def find_chat(
    client: TelegramClient,
    targets: list[int | str],
) -> tuple[Any, int | str] | None:
    """Pick the first target chat this account can access."""
    try:
        await client.get_dialogs()
    except Exception:  # noqa: BLE001
        pass

    for target in targets:
        peer = await try_resolve_safe(client, target)
        if peer is not None:
            return peer, target
    return None


class AccountState:
    __slots__ = (
        "client",
        "label",
        "next_emoji_index",
        "cooldown_until",
        "peer",
        "chat",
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
        # InputMediaDice = анимация (слоты/кубик), не статичный текст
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
    except Exception as exc:  # noqa: BLE001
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
    except Exception as exc:  # noqa: BLE001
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
        while True:
            sleep_for = seconds_until_next_minute()
            if sleep_for < 0.05:
                sleep_for += 60.0
            await asyncio.sleep(sleep_for)
            try:
                await run_cycle(accounts, targets)
            except Exception as exc:  # noqa: BLE001
                log.info("Сбой цикла: %s", exc)
    finally:
        for acc in accounts:
            await acc.client.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(description="Emoji sender for Telegram userbots")
    parser.add_argument("config", nargs="?", default="config.json")
    args = parser.parse_args()
    return asyncio.run(async_main(args.config))


if __name__ == "__main__":
    sys.exit(main())
