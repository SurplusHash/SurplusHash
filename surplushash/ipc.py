# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Bounded local control transport; the controller owns all state decisions."""

from __future__ import annotations

import json
import logging
import math
import os
import selectors
import socket
import stat
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Event
from typing import Final, NewType, TypeAlias

Json: TypeAlias = None | bool | int | float | str | list["Json"] | dict[str, "Json"]
Document: TypeAlias = dict[str, Json]
Uid = NewType("Uid", int)
Gid = NewType("Gid", int)
MAX_FRAME: Final = 4096
CONNECTION_TIMEOUT: Final = 1.0
RATE_WINDOW_SECONDS: Final = 1.0
RATE_MAX_PER_WINDOW: Final = 20
LOGGER: Final = logging.getLogger(__name__)
_LOAD_JSON: Final[Callable[..., Json]] = json.loads
_connection_log: dict[int, deque[float]] = {}
_connection_lock = threading.Lock()
# allow: SIZE_OK — trusted framing, credentials, rate limit, and typed boundary parsing are one transport unit.
class Verb(StrEnum):
    STATUS = "status"
    PAUSE = "pause"
    RESUME = "resume"
@dataclass(frozen=True, slots=True)
class Peer:
    uid: Uid
    gid: Gid


@dataclass(frozen=True, slots=True)
class Command:
    verb: Verb


Request: TypeAlias = Command
Handler: TypeAlias = Callable[[Request, Peer], Document]


class IPCError(Exception):
    def __init__(self, code: str, cause: OSError | None = None) -> None:
        super().__init__(code)
        self.code: str = code
        self.cause: OSError | None = cause


def _pairs(pairs: list[tuple[str, Json]]) -> Document:
    result: Document = {}
    for key, value in pairs:
        if key in result:
            raise IPCError("duplicate field")
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise IPCError("invalid JSON")


def _document(frame: bytes) -> Document:
    try:
        raw = _LOAD_JSON(frame, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise IPCError("invalid JSON") from exc
    if not isinstance(raw, dict):
        raise IPCError("expected object")
    return raw


def parse_request(frame: bytes) -> Request:
    raw = _document(frame)
    if set(raw) != {"cmd"} or not isinstance(raw["cmd"], str):
        raise IPCError("invalid command fields")
    try:
        return Command(Verb(raw["cmd"]))
    except ValueError as exc:
        raise IPCError("unknown command") from exc


def peer_credentials(connection: socket.socket) -> Peer:
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    uid = int.from_bytes(credentials[4:8], byteorder=sys.byteorder, signed=True)
    gid = int.from_bytes(credentials[8:12], byteorder=sys.byteorder, signed=True)
    return Peer(Uid(uid), Gid(gid))


def _frame(connection: socket.socket, deadline: float) -> bytes:
    data = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise IPCError("timeout")
        connection.settimeout(remaining)
        chunk = connection.recv(MAX_FRAME + 1 - len(data))
        if not chunk:
            raise IPCError("incomplete frame")
        data.extend(chunk)
        if len(data) > MAX_FRAME:
            raise IPCError("oversized frame")
        if b"\n" in data:
            if data.count(b"\n") != 1 or not data.endswith(b"\n"):
                raise IPCError("multiple commands")
            return bytes(data[:-1])


def _encode(document: Document) -> bytes:
    frame = json.dumps(document, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(frame) > MAX_FRAME:
        raise IPCError("oversized frame")
    return frame


def _rate_limited(uid: int) -> bool:
    now = time.monotonic()
    with _connection_lock:
        log = _connection_log.setdefault(uid, deque(maxlen=RATE_MAX_PER_WINDOW))
        while log and log[0] < now - RATE_WINDOW_SECONDS:
            log.popleft()
        if len(log) >= RATE_MAX_PER_WINDOW:
            return True
        log.append(now)
    return False


def _dispatch(connection: socket.socket, handler: Handler) -> None:
    deadline = time.monotonic() + CONNECTION_TIMEOUT
    try:
        peer = peer_credentials(connection)
        if _rate_limited(peer.uid):
            raise IPCError("rate limited")
        request = parse_request(_frame(connection, deadline))
        LOGGER.info("control command", extra={"uid": peer.uid, "gid": peer.gid, "verb": request.verb.value})
        if peer.uid != os.geteuid() or peer.gid < 0:
            raise IPCError("permission denied")
        response = handler(request, peer)
        encoded = _encode(response)
    except (IPCError, OSError) as exc:
        encoded = _encode({"ok": False, "error": exc.code if isinstance(exc, IPCError) else "connection error"})
    try:
        connection.settimeout(max(0.001, deadline - time.monotonic()))
        connection.sendall(encoded)
    except OSError as exc:
        raise IPCError("connection error") from exc


def serve(fd: int, handler: Handler, stop_event: Event, *, bound: Event) -> None:
    """Bind using the controller's already pinned private IPC directory."""
    name = "control.sock"
    identity: tuple[int, int] | None = None
    try:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener, selectors.DefaultSelector() as selector:
                # Bind relative to the pinned directory; never unlink preexisting entries.
                listener.bind(f"/proc/self/fd/{fd}/{name}")
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                identity = (info.st_dev, info.st_ino)
                os.chmod(name, 0o600, dir_fd=fd)
                listener.listen(16)
                listener.setblocking(False)
                if bound is not None:
                    bound.set()
                _ = selector.register(listener, selectors.EVENT_READ)
                while not stop_event.is_set():
                    for _key, _mask in selector.select(0.05):
                        connection = listener.accept()[0]
                        with connection:
                            try:
                                _dispatch(connection, handler)
                            except IPCError:
                                LOGGER.warning("control connection closed")
        finally:
            if identity is not None:
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == identity:
                        os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
    except (OSError, KeyError, RuntimeError, ValueError) as exc:
        raise IPCError("socket setup or connection error") from exc


def call(cmd: Document, timeout: float = 5, *, path: Path) -> Document:
    """One command per connection; a single deadline covers connect/send/receive."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise IPCError("invalid timeout")
    frame = _encode(cmd)
    _ = parse_request(frame[:-1])
    deadline = time.monotonic() + timeout
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(path))
            connection.sendall(frame)
            return _document(_frame(connection, deadline))
    except TimeoutError as exc:
        raise IPCError("timeout") from exc
    except PermissionError as exc:
        raise IPCError("permission denied", exc) from exc
    except FileNotFoundError as exc:
        raise IPCError("socket missing", exc) from exc
    except ConnectionRefusedError as exc:
        raise IPCError("connection refused", exc) from exc
    except OSError as exc:
        raise IPCError("connection error", exc) from exc
