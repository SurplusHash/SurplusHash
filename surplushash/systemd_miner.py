# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Miner lifecycle adapter for the fixed, hardened systemd unit."""

from pathlib import Path
from typing import Final

from .config import Config
from .controller_io import Operation
from .deployment import checked
from .miner_backend import BackendCapabilities
from .paths import UNIT_MINER
from .runtime_spec import publish

SYSTEMCTL: Final = "/usr/bin/systemctl"
CGROUP_ROOT: Final = Path("/sys/fs/cgroup")


class SystemdMiner:
    capabilities: Final = BackendCapabilities(hugepage_leases=True)

    def publish(self, cfg: Config, operation: Operation) -> None:
        publish(cfg, operation.generation, operation.mode.value)

    def start(self) -> bool:
        _ = checked((SYSTEMCTL, "start", UNIT_MINER), 3)
        # ExecCondition can skip activation without systemctl start failing.
        return checked((SYSTEMCTL, "show", UNIT_MINER, "--property=ActiveState", "--value"), 1) == "active"

    def stop(self, timeout: float) -> None:
        _ = checked((SYSTEMCTL, "stop", UNIT_MINER), timeout)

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
        except (OSError, RuntimeError, ValueError):
            return False


SYSTEMD_MINER: Final = SystemdMiner()
