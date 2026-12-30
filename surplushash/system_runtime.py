# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""System service assembly, supervision, and protected runtime cleanup."""

from __future__ import annotations

import errno
import grp
import os
import pwd
import stat
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from . import ipc, systemd
from .config import Config
from .deployment import ENV, Tree
from .execution import ExecutionProfile
from .hugepages import LeaseManager, Roots
from .miner_backend import MinerBackend
from .paths import SYSTEM_PATHS, DeploymentPaths
from .sysdetect import Capabilities
from .systemd_miner import SYSTEMD_MINER


@dataclass(frozen=True, slots=True)
class SystemdLifecycle:
    notify_socket: str

    def ready(self) -> None:
        systemd.notify_ready(self.notify_socket)

    def worker_shutdown_failed(self) -> NoReturn:
        # BindsTo stops the miner. ExecStopPost independently verifies
        # the cgroup before removing anything after controller workers are gone.
        os._exit(1)


def _remove_runtime(tree: Tree, directory: str, gid: int, names: tuple[str, ...], *, socket_file: bool = False) -> None:
    """Remove only validated fixed artifacts; preserve foreign entries/parents."""
    try:
        with ExitStack() as stack:
            child = tree.pin(stack, directory)
            info = os.fstat(child)
            if info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o750:
                raise OSError("unsafe protected runtime directory")
            present = []
            for name in names:
                try:
                    info = os.stat(name, dir_fd=child, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                kind = stat.S_ISSOCK(info.st_mode) if socket_file else stat.S_ISREG(info.st_mode)
                mode = 0o660 if socket_file else 0o640
                if not kind or info.st_uid != tree.uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != mode:
                    raise OSError("unsafe protected runtime artifact")
                present.append(name)
            for name in present:
                os.unlink(name, dir_fd=child)
            os.fsync(child)
            parent = tree.pin(stack, str(Path(directory).parent))
            try:
                os.rmdir(Path(directory).name, dir_fd=parent)
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
            os.fsync(parent)
    except FileNotFoundError:
        pass


class SystemHugepages:
    """Root-owned hugepage leases are selected by the system deployment."""

    def __init__(self, cfg: Config, paths: DeploymentPaths, backend: MinerBackend) -> None:
        self.config = cfg.hugepages
        self.backend = backend
        self.manager = LeaseManager(roots=Roots(state=paths.state_dir), empty_proof=backend.empty)
        self.numa = Capabilities.detect(environ=ENV).numa_nodes if self.config.enabled else None

    def reserve(self) -> None:
        _ = self.manager.reserve_after_authorization(self.config.enabled, self.numa,
                                                     self.config.pages, authorized=True)

    def release(self) -> bool:
        result = self.manager.cleanup()
        return not result.warning or self.backend.empty() is True


def system_resources(cfg: Config, paths: DeploymentPaths, backend: MinerBackend) -> SystemHugepages | None:
    return SystemHugepages(cfg, paths, backend) if backend.capabilities.hugepage_leases else None


def cleanup_artifacts(paths: DeploymentPaths, backend: MinerBackend) -> int:
    result = LeaseManager(roots=Roots(state=paths.state_dir), empty_proof=backend.empty).cleanup()
    if result.warning:
        return 1
    tree = Tree()
    _remove_runtime(tree, str(paths.miner_run_dir), pwd.getpwnam("xmrig").pw_gid,
                    (paths.operation_spec.name, paths.benchmark_config.name))
    _remove_runtime(tree, str(paths.ipc_dir), grp.getgrnam("surplushash").gr_gid,
                    (paths.control_socket.name,), socket_file=True)
    return 0


def cleanup() -> int:
    """ExecStopPost entry. Independently prove vacancy before protected cleanup."""
    if os.geteuid() != 0 or SYSTEMD_MINER.empty() is not True:
        return 1
    return cleanup_artifacts(SYSTEM_PATHS, SYSTEMD_MINER)


def system_profile() -> ExecutionProfile | None:
    if os.geteuid() != 0:
        return None
    _ = os.environ.pop("SURPLUSHASH_RUN_DIR", None)
    _ = os.environ.pop("SURPLUSHASH_HWMON_ROOT", None)
    _ = os.environ.pop("SURPLUSHASH_STATE_FILE", None)
    notify_socket = os.environ.get("NOTIFY_SOCKET")
    if not notify_socket:
        print("surplushash: controller must be invoked by systemd (NOTIFY_SOCKET missing)", file=sys.stderr)
        return None
    return ExecutionProfile(SYSTEM_PATHS, SYSTEMD_MINER, SystemdLifecycle(notify_socket),
                            0, ipc.serve, cleanup_artifacts, system_resources)
