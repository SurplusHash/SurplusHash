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
import subprocess
import sys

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
    parser.add_argument("--check-pid-namespace", action="store_true",
                        help="try creating an ephemeral user/PID namespace and verify child identity")
    args = parser.parse_args()
    if os.getuid() == 0 or os.geteuid() == 0:
        parser.error("run as the intended unprivileged account")
    print(json.dumps({
        "architecture": platform.machine(),
        "kernel_release": platform.release(),
        "python_version": platform.python_version(),
        "pid_namespace_check": pid_namespace_check() if args.check_pid_namespace else None,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
