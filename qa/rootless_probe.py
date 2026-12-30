# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Supervision inventory for the intended unprivileged account.

Run inside the environment that will host SurplusHash. The default inventory
is read-only. Run the lifecycle smoke test on the target environment before
enabling the backend.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple


class Mount(NamedTuple):
    root: Path
    target: Path
    kind: str
    writable: bool


_NAMESPACE_CHECK = """
import ctypes
import os
from pathlib import Path

CLONE_NEWPID = 0x20000000
CLONE_NEWUSER = 0x10000000
libc = ctypes.CDLL(None, use_errno=True)
uid, gid = os.geteuid(), os.getegid()
stage = 'unshare'
try:
    if libc.unshare(CLONE_NEWUSER | CLONE_NEWPID) != 0:
        raise OSError(ctypes.get_errno(), 'unshare')
    stage = 'id_mapping'
    Path('/proc/self/uid_map').write_text(f'{uid} {uid} 1\\n')
    Path('/proc/self/setgroups').write_text('deny\\n')
    Path('/proc/self/gid_map').write_text(f'{gid} {gid} 1\\n')
    stage = 'fork'
    child = os.fork()
    if child == 0:
        os._exit(0 if (os.getpid(), os.geteuid(), os.getegid()) == (1, uid, gid) else 1)
    _, status = os.waitpid(child, 0)
    print('available' if status == 0 else 'unexpected_child_identity')
except OSError as error:
    print(f'{stage}_errno_{error.errno}')
"""


def read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return None


def decode_path(value: str) -> Path:
    return Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), value))


def parse_mounts(document: str) -> list[Mount]:
    mounts = []
    for line in document.splitlines():
        first, _, second = line.partition(" - ")
        fields, filesystem = first.split(), second.split()
        if len(fields) >= 6 and len(filesystem) >= 3:
            writable = "rw" in fields[5].split(",") and "rw" in filesystem[2].split(",")
            mounts.append(Mount(decode_path(fields[3]), decode_path(fields[4]), filesystem[0], writable))
    return mounts


def current_cgroup(mounts: list[Mount], membership: str) -> Path | None:
    for line in membership.splitlines():
        hierarchy, separator, name = line.partition("::")
        if hierarchy != "0" or not separator or not name.startswith("/"):
            continue
        group = Path(name)
        if ".." in group.parts:
            return None
        for mount in mounts:
            if mount.kind == "cgroup2" and group.is_relative_to(mount.root):
                candidate = mount.target / group.relative_to(mount.root)
                if (candidate / "cgroup.procs").is_file():
                    return candidate
    return None


def inspect(directory: Path | None, mounts: list[Mount]) -> dict[str, object] | None:
    if directory is None:
        return None
    directory = directory.resolve()
    mount = max((entry for entry in mounts if directory.is_relative_to(entry.target)),
                key=lambda entry: len(entry.target.parts), default=None)
    if mount is None or mount.kind != "cgroup2" or not directory.is_dir():
        return None
    events = read(directory / "cgroup.events") or ""
    kill = directory / "cgroup.kill"
    return {
        "type": read(directory / "cgroup.type"),
        "mount_writable": mount.writable,
        "directory_writable": os.access(directory, os.W_OK | os.X_OK),
        "procs_writable": os.access(directory / "cgroup.procs", os.W_OK),
        "recursive_population_readable": any(line in ("populated 0", "populated 1")
                                             for line in events.splitlines()),
        "kill_present": kill.is_file(),
        "kill_writable": os.access(kill, os.W_OK),
    }


def user_systemd() -> bool:
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return False
    try:
        result = subprocess.run([systemctl, "--user", "show", "--property=Version", "--value"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
                                check=False, env={**os.environ, "SYSTEMD_PAGER": "cat"})
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def pidfd_available() -> bool:
    if not hasattr(os, "pidfd_open"):
        return False
    try:
        os.close(os.pidfd_open(os.getpid()))
    except OSError:
        return False
    return True


def pid_namespace_check() -> str:
    try:
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", _NAMESPACE_CHECK],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
                                check=False, text=True)
    except subprocess.TimeoutExpired:
        return "timed_out"
    except OSError:
        return "unavailable"
    return (result.stdout.strip() or "unavailable") if result.returncode == 0 else "unavailable"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delegated-cgroup", type=Path, help="existing candidate cgroup directory")
    parser.add_argument("--check-pid-namespace", action="store_true",
                        help="try creating an ephemeral user/PID namespace and verify child identity")
    args = parser.parse_args()
    if os.getuid() == 0 or os.geteuid() == 0:
        parser.error("run as the intended unprivileged account")
    mounts = parse_mounts(read(Path("/proc/self/mountinfo")) or "")
    current = current_cgroup(mounts, read(Path("/proc/self/cgroup")) or "")
    print(json.dumps({
        "architecture": platform.machine(),
        "kernel_release": platform.release(),
        "python_version": platform.python_version(),
        "systemd_pid1": read(Path("/proc/1/comm")) == "systemd",
        "systemd_user_manager_reachable": user_systemd(),
        "pidfd_available": pidfd_available(),
        "pid_namespace_check": pid_namespace_check() if args.check_pid_namespace else None,
        "cgroup_mounts": sorted({mount.kind for mount in mounts if mount.kind in {"cgroup", "cgroup2"}}),
        "current_cgroup_v2": inspect(current, mounts),
        "delegated_cgroup_v2": inspect(args.delegated_cgroup, mounts),
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
