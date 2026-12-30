# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Fixed stack operations; manual state changes belong solely to controller IPC."""

import re
import sys
from typing import Literal, Protocol, assert_never

from . import ipc
from .state import BLOCKERS, EXTERNAL_BLOCKER


class Client(Protocol):
    def __call__(self, command: ipc.Document, /, *, timeout: float) -> ipc.Document: ...


class OperationError(Exception):
    def __init__(self, operation: str, detail: str) -> None:
        self.operation: str = operation
        self.detail: str = detail
        super().__init__(f"{operation}: {detail}")


def _safe_text(text: str) -> str:
    """Keep controller feedback single-line and redact the credential format."""
    return re.sub(r"[0-9a-fA-F]{64}", "[redacted]", " ".join(text.split()))[:512]


def _request(command: str, client: Client) -> ipc.Document:
    response = client({"cmd": command}, timeout=1)
    if response.get("ok") is not True:
        error = response.get("error")
        raise OperationError(command, _safe_text(error) if isinstance(error, str) else "controller rejected request")
    return response


def manual(command: Literal["pause", "resume"], client: Client) -> int:
    """Socket permissions gate access; resume never claims a successful launch."""
    try:
        _ = _request(command, client)
        match command:
            case "pause":
                message = "Mining paused manually."
            case "resume":
                response = _request("status", client)
                blockers, reasons = response.get("blockers"), response.get("reasons")
                if not isinstance(blockers, list) or not isinstance(reasons, dict):
                    raise OperationError(command, "manual resume accepted; blocker status unavailable")
                active: list[tuple[str, str]] = []
                for name in blockers:
                    if (not isinstance(name, str) or name not in (*BLOCKERS, EXTERNAL_BLOCKER)
                            or not isinstance(reasons.get(name), str)):
                        raise OperationError(command, "manual resume accepted; invalid blocker status")
                    reason = reasons[name]
                    if isinstance(reason, str):
                        active.append((name, _safe_text(reason)))
                if set(reasons) != {name for name, _ in active}:
                    raise OperationError(command, "manual resume accepted; inconsistent blocker status")
                message = ("Manual pause cleared: still blocked by " +
                           "; ".join(f"{name} ({reason})" for name, reason in active) + "." if active else
                           "Manual pause cleared: no blockers active (not a mining-start confirmation).")
            case _:
                assert_never(command)
    except (ipc.IPCError, OSError):
        print(f"surplushash: {command}: controller unavailable or socket access denied; check the foreground controller and deployment directory", file=sys.stderr)
        return 1
    except OperationError as exc:
        print(f"surplushash: {exc}", file=sys.stderr)
        return 1
    print(message)
    return 0
