# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Miner lifecycle adapter for the fixed, hardened systemd unit."""

import math
import time
from collections.abc import Callable
from pathlib import Path
from subprocess import TimeoutExpired
from threading import Lock
from typing import Final

from .config import Config
from .controller_io import Operation
from .deployment import checked
from .miner_backend import BackendCapabilities
from .paths import SYSTEM_PATHS, UNIT_MINER, DeploymentPaths
from .runtime_spec import publish

SYSTEMCTL: Final = "/usr/bin/systemctl"
CGROUP_ROOT: Final = Path("/sys/fs/cgroup")


class SystemdMiner:
    capabilities: Final = BackendCapabilities(hugepage_leases=True)

    def __init__(self, paths: DeploymentPaths = SYSTEM_PATHS,
                 *, clock: Callable[[], float] = time.monotonic) -> None:
        self.paths = paths
        self.clock = clock
        self._command_lock = Lock()
        self._published: Operation | None = None

    def publish(self, cfg: Config, operation: Operation) -> None:
        self._published = None
        publish(cfg, operation.generation, operation.mode.value, paths=self.paths)
        self._published = operation

    def start(self, operation: Operation, deadline: float, authorize: Callable[[], bool]) -> bool:
        remaining = deadline - self.clock()
        if not math.isfinite(remaining) or remaining <= 0 or not self._command_lock.acquire(blocking=False):
            return False
        try:
            if self._published != operation or self.clock() >= deadline or not authorize():
                return False
            remaining = deadline - self.clock()
            if remaining <= 0:
                return False
            _ = checked((SYSTEMCTL, "start", UNIT_MINER), min(3, remaining))
            # ExecCondition consumes current controller authority independently.
            # It can skip activation without systemctl start reporting failure.
            remaining = deadline - self.clock()
            return remaining > 0 and checked(
                (SYSTEMCTL, "show", UNIT_MINER, "--property=ActiveState", "--value"),
                min(1, remaining),
            ) == "active" and self.clock() < deadline
        finally:
            self._command_lock.release()

    def stop(self, timeout: float) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("invalid miner stop timeout")
        deadline = self.clock() + timeout
        if not self._command_lock.acquire(timeout=timeout):
            raise TimeoutError("systemd miner activation has not drained")
        try:
            self._published = None
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise TimeoutError("systemd miner stop deadline expired")
            _ = checked((SYSTEMCTL, "stop", UNIT_MINER), remaining)
        finally:
            self._command_lock.release()

    def empty(self) -> bool:
        try:
            shown = checked((SYSTEMCTL, "show", UNIT_MINER, "--property=ActiveState,SubState,ControlGroup"), 1)
            fields = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
            group = fields.get("ControlGroup")
            if fields.get("ActiveState") in {"inactive", "failed"} and fields.get("SubState") in {"dead", "failed"} and group == "":
                return True
            if group is None or not group.startswith("/") or group == "/" or ".." in Path(group).parts:
                return False
            path = CGROUP_ROOT / group.removeprefix("/")
            events = (path / "cgroup.events").read_text().splitlines()
            return events.count("populated 0") == 1 and not (path / "cgroup.procs").read_text().strip()
        except (OSError, RuntimeError, ValueError, TimeoutExpired):
            return False


SYSTEMD_MINER: Final = SystemdMiner()

# System deployment proof used by maintenance and QA entry points.
empty = SYSTEMD_MINER.empty
