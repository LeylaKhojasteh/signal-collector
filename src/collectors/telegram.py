"""Telegram MTProto collector primitives (Telethon based).

Read-only by design: this module never sends messages, joins chats, forwards or
stores message contents. The history probe only reports counts and timestamps.
"""
from __future__ import annotations

import asyncio
import getpass
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError, SessionPasswordNeededError
from telethon.tl.types import Channel, Chat, PeerChannel, User

from src.config import Settings


class SessionLockError(RuntimeError):
    """Raised when another process already owns the Telegram session."""


class SessionLock:
    """Process-level exclusive lock for one Telethon session file.

    Telethon's SQLite session must never be opened by two collectors at once.
    The OS releases the lock automatically if the process dies.
    """

    def __init__(self, session_path: Path | str) -> None:
        self.path = Path(str(session_path) + ".lock")
        self._fh: Any = None

    def acquire(self) -> "SessionLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            fh.seek(0)
            if not fh.read(1):
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise SessionLockError(
                "Telegram session is already in use by another process; "
                "stop the other collector before starting this one"
            ) from exc
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()).encode("ascii"))
        fh.flush()
        self._fh = fh
        return self

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()

    def __enter__(self) -> "SessionLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@dataclass(frozen=True)
class ProbeResult:
    """Accessibility summary of one source. Deliberately holds no message text."""

    source: str
    accessible: bool
    approx_message_count: int | None = None
    count_is_lower_bound: bool = False
    newest_message_at: datetime | None = None
    oldest_message_at: datetime | None = None
    error: str | None = None


def describe_error(exc: BaseException) -> str:
    """Short, safe error description (no credentials / message bodies)."""
    name = type(exc).__name__
    if isinstance(exc, FloodWaitError):
        seconds = getattr(exc, "seconds", None)
        return f"FloodWaitError: wait {seconds}s required"
    text = str(exc).replace("\n", " ").strip()
    if len(text) > 160:
        text = text[:157] + "..."
    return f"{name}: {text}" if text else name


def is_forwarded_message(msg: Any) -> bool:
    """Return True when Telethon marks a message as forwarded from another chat."""
    return getattr(msg, "fwd_from", None) is not None or getattr(msg, "forward", None) is not None


def message_text(msg: Any) -> str | None:
    """Return the original unformatted message content when available."""
    raw = getattr(msg, "raw_text", None)
    if isinstance(raw, str) and raw != "":
        return raw
    text = getattr(msg, "text", None)
    if isinstance(text, str) and text != "":
        return text
    return None


def is_channel_entity(entity: Any) -> bool:
    """Validate that a resolved peer is a broadcast channel or supergroup.

    Real Telethon entities are checked with isinstance. Lightweight test doubles
    without Telegram identity fields are accepted; user/chat-like objects are not.
    """
    if isinstance(entity, Channel):
        return True
    if isinstance(entity, (User, Chat)):
        return False
    cls_name = type(entity).__name__
    if cls_name in {"User", "Chat", "UserEmpty", "ChatForbidden", "ChatEmpty"}:
        return False
    if cls_name in {"Channel", "ChannelForbidden"}:
        return True
    if any(hasattr(entity, attr) for attr in ("first_name", "last_name", "phone", "bot")):
        return False
    return True


def event_channel_id(event: Any) -> int | None:
    """Return the channel id only when the event's peer is actually a channel."""
    chat_id = getattr(event, "chat_id", None)
    if chat_id is None:
        return None
    try:
        real_id, peer_type = utils.resolve_id(int(chat_id))
    except Exception:  # noqa: BLE001
        return None
    if peer_type is not PeerChannel:
        return None
    return int(real_id)


def build_client(settings: Settings, *, catch_up: bool = False) -> TelegramClient:
    """Create the project's own Telethon client and session.

    Native catch-up is enabled explicitly after event handlers are registered;
    enabling ``catch_up=True`` at construction can dispatch recovered updates
    before the collector has registered its handlers.
    """
    settings.session_path.parent.mkdir(parents=True, exist_ok=True)
    return TelegramClient(
        str(settings.session_path),
        settings.api_id,
        settings.api_hash,
        proxy=settings.proxy,  # ("socks5", host, port) via python-socks
        flood_sleep_threshold=settings.flood_sleep_threshold,
        timeout=settings.request_timeout,
        catch_up=catch_up,
    )


async def connection_status(client: TelegramClient) -> dict[str, Any]:
    """Read-only connection/auth status. No secrets are returned."""
    status: dict[str, Any] = {"connected": bool(client.is_connected()), "authorized": False,
                              "username": None, "user_id": None}
    if not status["connected"]:
        return status
    try:
        status["authorized"] = bool(await client.is_user_authorized())
    except Exception as exc:  # noqa: BLE001 - status probe must not crash
        status["error"] = describe_error(exc)
        return status
    if status["authorized"]:
        me = await client.get_me()
        if me is not None:
            status["username"] = getattr(me, "username", None)
            status["user_id"] = getattr(me, "id", None)
    return status


async def interactive_login(client: TelegramClient, phone: str) -> Any:
    """Local interactive login (code / 2FA password are read from stdin, never printed)."""
    if not phone:
        phone = input("International phone number (e.g. +98912...): ").strip()
    await client.connect()
    if await client.is_user_authorized():
        return await client.get_me()
    sent = await client.send_code_request(phone)
    code = input("Telegram login code: ").strip()
    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
    except SessionPasswordNeededError:
        password = getpass.getpass("Two-step verification password: ")
        await client.sign_in(password=password)
    return await client.get_me()


async def _approx_count(client: Any, entity: Any, max_messages: int) -> tuple[int | None, bool]:
    """Approximate accessible message count.

    Returns ``(count, is_lower_bound)``. Uses the cheap total from ``limit=0`` when
    available; otherwise walks history with a hard cap and marks the count as a
    lower bound. Text is never retained.
    """
    quick = await client.get_messages(entity, limit=0)
    total = getattr(quick, "total", None)
    if total:
        return int(total), False
    count = 0
    capped = False
    async for _msg in client.iter_messages(entity, limit=max_messages + 1):
        count += 1
        if count > max_messages:
            capped = True
            break
    if capped:
        return max_messages, True
    return count, False


async def _oldest_message(client: Any, entity: Any) -> Any | None:
    async for msg in client.iter_messages(entity, limit=1, reverse=True):
        return msg
    return None


async def probe_source_history(client: Any, source: str | int, settings: Settings) -> ProbeResult:
    """Probe how much history of one source is accessible (read-only)."""
    source_label = str(source)
    try:
        entity = await client.get_entity(source)
        newest_msgs = await client.get_messages(entity, limit=1)
        newest = newest_msgs[0].date if newest_msgs else None
        oldest_msg = await _oldest_message(client, entity)
        oldest = oldest_msg.date if oldest_msg is not None else None
        count, lower_bound = await _approx_count(client, entity, settings.probe_max_messages)
        return ProbeResult(
            source=source_label,
            accessible=True,
            approx_message_count=count,
            count_is_lower_bound=lower_bound,
            newest_message_at=newest,
            oldest_message_at=oldest,
        )
    except FloodWaitError as exc:
        return ProbeResult(source=source_label, accessible=False, error=describe_error(exc))
    except Exception as exc:  # noqa: BLE001 - per-source error goes into the report
        return ProbeResult(source=source_label, accessible=False, error=describe_error(exc))


async def probe_sources(
    client: Any, sources: Iterable[str | int], settings: Settings
) -> list[ProbeResult]:
    """Probe each configured source sequentially with a small delay between calls."""
    items = list(sources)
    results: list[ProbeResult] = []
    for idx, source in enumerate(items):
        results.append(await probe_source_history(client, source, settings))
        if idx < len(items) - 1 and settings.probe_delay_seconds > 0:
            await asyncio.sleep(settings.probe_delay_seconds)
    return results
