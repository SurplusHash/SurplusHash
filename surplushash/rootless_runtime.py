# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Foreground deployment for a dedicated unprivileged Linux account."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import ExitStack, suppress
from functools import partial
from pathlib import Path
from uuid import UUID

from . import config, ipc, runtime
from .cli_ops import manual
from .rootless_miner import NamespaceMiner, open_binary, open_trusted, rootless_config
from .rootless_supervisor import MARKER


def recover_marker(state: int) -> None:
    try:
        fd = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state)
    except FileNotFoundError:
        return
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError("unsafe namespace workload marker")
        raw = source.read(40).decode("ascii").strip()
    if not raw:
        raise OSError("namespace termination is unproven; inspect the retained workload marker")
    if UUID(raw) == UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()):
        raise OSError("namespace termination is unproven on this boot; restart after reboot")
    os.unlink(MARKER, dir_fd=state)
    os.fsync(state)


def run(directory: Path, state: int) -> int:
    if not os.getuid() or not os.geteuid():
        raise OSError("the controller requires an unprivileged account")
    with ExitStack() as stack:
        lock = os.open("instance.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_NONBLOCK,
                       0o600, dir_fd=state)
        stack.callback(os.close, lock)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError("unsafe rootless instance lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OSError("rootless controller or namespace supervisor is already active") from error
        recover_marker(state)

        cfg_fd = os.open("config.toml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state)
        with os.fdopen(cfg_fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 128 * 1024):
                raise OSError("config.toml must be a private regular file below 128 KiB")
            cfg = config.parse(source.read(128 * 1024 + 1), miner_binary=directory / "xmrig")
        rootless_config(cfg)
        os.close(open_binary(Path(cfg.xmrig.binary)))

        with suppress(FileExistsError):
            os.mkdir("ipc", mode=0o700, dir_fd=state)
        control = os.open("ipc", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=state)
        stack.callback(os.close, control)
        owner = os.fstat(control)
        if (owner.st_uid != os.geteuid() or owner.st_gid != os.getegid() or stat.S_IMODE(owner.st_mode) != 0o700):
            raise OSError("unsafe rootless IPC directory")
        # Acquiring the shared instance lock proves that neither a previous
        # controller nor its watchdog can still own the socket.
        with suppress(FileNotFoundError):
            stale = os.stat("control.sock", dir_fd=control, follow_symlinks=False)
            if not stat.S_ISSOCK(stale.st_mode) or stale.st_uid != os.geteuid():
                raise OSError("unsafe rootless control socket")
            os.unlink("control.sock", dir_fd=control)

        backend = NamespaceMiner(state, lock)
        result = runtime.run(cfg, directory, control, backend)
        if not backend.empty():
            raise OSError("namespace termination is unproven")
        return result


def main(argv: Sequence[str], *, geteuid: Callable[[], int] = os.geteuid) -> int:
    parser = argparse.ArgumentParser(prog="surplushash")
    from .identity import display

    parser.add_argument("--version", action="version", version=display())
    parser.add_argument("--directory", type=Path, required=True,
                        help="absolute path to the dedicated account's private deployment directory")
    parser.add_argument("action", choices=("run", "status", "pause", "resume"))
    args = parser.parse_args(argv)
    if os.getuid() == 0 or geteuid() == 0:
        print("surplushash: SurplusHash requires an unprivileged account", file=sys.stderr)
        return 2
    try:
        directory: Path = args.directory
        state = open_trusted(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            meta = os.fstat(state)
            if meta.st_uid != geteuid() or stat.S_IMODE(meta.st_mode) != 0o700:
                raise OSError("the rootless deployment directory must be owned by this user with mode 0700")
            if args.action == "run":
                logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
                return run(directory, state)
            client = partial(ipc.call, path=directory / "ipc/control.sock")
            if args.action == "pause":
                return manual("pause", client)
            if args.action == "resume":
                return manual("resume", client)
            result = client({"cmd": "status"}, timeout=1)
            print(json.dumps(result, indent=2))
            return 0 if result.get("ok") is True else 1
        finally:
            os.close(state)
    except (OSError, ValueError, RuntimeError, ipc.IPCError, subprocess.SubprocessError) as error:
        print(f"surplushash: rootless: {error}", file=sys.stderr)
        return 1
