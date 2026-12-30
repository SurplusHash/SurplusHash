# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Fixed production paths for Surplushash.

Artifact identities (receipts, configs, display strings) keep their logical
``/opt`` or ``/usr/local`` spelling.  Only descriptor-anchored I/O walks follow
the pinned :class:`~surplushash.layout.Layout` physical redirect.
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .layout import Layout, LayoutError, LayoutKind, probe, validate_handle

_REDIRECTABLE: Final = (Path("/opt"), Path("/usr/local"))


def _is_under(path: Path, prefix: Path) -> bool:
    return path == prefix or path.is_relative_to(prefix)


def _require_undrifted(layout: Layout) -> None:
    """Refuse when a pinned prefix no longer matches its physical path."""
    for key, physical in (("opt", layout.opt_physical), ("local", layout.local_physical)):
        handle = layout.descriptor_handles.get(key)
        if handle is not None and not validate_handle(handle, physical):
            raise LayoutError("consumer-drift", str(physical))


def physical_path(path: Path, root: Path, layout: Layout | None) -> Path:
    """Map a logical artifact name to its pinned physical path.

    A pinned prefix whose physical path no longer matches its pinned handle
    refuses with :class:`LayoutError` rather than falling back to a substituted
    target.  ``layout=None`` keeps the conventional spelling (no probe).
    """
    if layout is None:
        return path
    _require_undrifted(layout)
    if layout.kind is LayoutKind.CONVENTIONAL:
        return path
    for logical, physical in ((root / "opt", layout.opt_physical),
                              (root / "usr/local", layout.local_physical)):
        if _is_under(path, logical):
            return physical / path.relative_to(logical)
    return path


def pin_prefix(stack: ExitStack, path: Path, root: Path,
               layout: Layout | None) -> tuple[int, tuple[str, ...]]:
    """Start a no-follow walk at the matching pinned physical prefix.

    Production lazily probes the real root only when the requested path can be
    redirected (under ``/opt`` or ``/usr/local``); the stack owns every layout
    it creates.  An explicit fixture root without a layout keeps the
    conventional walk, so private temp trees never probe the host.
    """
    selected = layout
    if selected is None and root == Path("/") and any(_is_under(path, prefix)
                                                     for prefix in _REDIRECTABLE):
        selected = probe(root)
        _ = stack.callback(selected.close)
    mapped = physical_path(path, root, selected)
    if selected is not None:
        for key, physical in (("opt", selected.opt_physical), ("local", selected.local_physical)):
            if mapped.is_relative_to(physical) and key in selected.descriptor_handles:
                fd = os.dup(selected.descriptor_handles[key])
                _ = stack.callback(os.close, fd)
                return fd, mapped.relative_to(physical).parts
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    _ = stack.callback(os.close, fd)
    return fd, mapped.relative_to(root).parts


@dataclass(frozen=True, slots=True)
class DeploymentPaths:
    """Logical locations selected by the deployment, before trusted path walks."""

    config_dir: Path
    state_dir: Path
    ipc_dir: Path
    miner_run_dir: Path
    app_dir: Path
    launcher: Path
    unit_dir: Path
    miner_binary: Path = Path("/opt/xmrig/current/xmrig")

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def miner_config(self) -> Path:
        return self.config_dir / "xmrig.json"

    @property
    def miner_runtime_config(self) -> Path:
        return self.config_dir / "xmrig.runtime.json"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def lifecycle_lease(self) -> Path:
        return self.state_dir / "lifecycle-lease.json"

    @property
    def retirement_latch(self) -> Path:
        return self.state_dir / "lifecycle.json"

    @property
    def hugepage_lease(self) -> Path:
        return self.state_dir / "hugepage-lease.json"

    @property
    def deployment_spec(self) -> Path:
        return self.config_dir / "deployment.json"

    @property
    def control_socket(self) -> Path:
        return self.ipc_dir / "control.sock"

    @property
    def operation_spec(self) -> Path:
        return self.miner_run_dir / "operation.json"

    @property
    def benchmark_config(self) -> Path:
        return self.miner_run_dir / "benchmark.json"


SYSTEM_PATHS: Final = DeploymentPaths(
    config_dir=Path("/etc/surplushash"),
    state_dir=Path("/var/lib/surplushash"),
    ipc_dir=Path("/run/surplushash/ipc"),
    miner_run_dir=Path("/run/surplushash-miner/private"),
    app_dir=Path("/opt/surplushash"),
    launcher=Path("/usr/local/bin/surplushash"),
    unit_dir=Path("/etc/systemd/system"),
)

ETC_DIR: Final = SYSTEM_PATHS.config_dir
CONFIG_TOML: Final = SYSTEM_PATHS.config_file
XMRIG_JSON: Final = SYSTEM_PATHS.miner_config
XMRIG_RUNTIME_JSON: Final = SYSTEM_PATHS.miner_runtime_config

STATE_DIR: Final = SYSTEM_PATHS.state_dir
STATE_FILE: Final = SYSTEM_PATHS.state_file
HUGEPAGE_LEASE_FILE: Final = SYSTEM_PATHS.hugepage_lease
INSTALL_MANIFEST_FILE: Final = STATE_DIR / "install-manifest.json"
RUN_DIR: Final = SYSTEM_PATHS.ipc_dir
CONTROL_SOCK: Final = SYSTEM_PATHS.control_socket
MINER_RUN_DIR: Final = SYSTEM_PATHS.miner_run_dir

OPT_DIR: Final = SYSTEM_PATHS.app_dir
OPT_SRC: Final = OPT_DIR / "src"
XMRIG_OPT: Final = Path("/opt/xmrig")
XMRIG_CURRENT: Final = SYSTEM_PATHS.miner_binary
CLI_PATH: Final = SYSTEM_PATHS.launcher

UNIT_CONTROLLER: Final = "surplushash.service"
UNIT_MINER: Final = "surplushash-xmrig.service"

SURPLUSHASH_SYSFS_ROOT: Final = "SURPLUSHASH_SYSFS_ROOT"
SURPLUSHASH_HWMON_ROOT: Final = "SURPLUSHASH_HWMON_ROOT"
SURPLUSHASH_RUN_DIR: Final = "SURPLUSHASH_RUN_DIR"
SURPLUSHASH_STATE_FILE: Final = "SURPLUSHASH_STATE_FILE"
