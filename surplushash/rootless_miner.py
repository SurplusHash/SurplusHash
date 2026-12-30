# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Rootless miner activation and termination through a namespace watchdog."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import socket
import stat
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock

from .config import Config, validate
from .controller_io import Operation
from .ipc import Document
from .rootless_supervisor import MARKER, boottime, receive


def open_trusted(path: Path, flags: int) -> int:
    """Open through pinned directories controlled by root or the current UID."""
    if not path.is_absolute() or ".." in path.parts or path.anchor != "/":
        raise ValueError("expected an absolute path without parent traversal")
    with ExitStack() as stack:
        fd = os.open("/", os.O_DIRECTORY | os.O_RDONLY)
        stack.callback(os.close, fd)
        for part in path.parts[1:-1]:
            fd = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            root_sticky = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not root_sticky):
                raise OSError("unsafe rootless path ancestor")
        return os.open(path.name or ".", flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)


def open_binary(path: Path) -> int:
    fd = open_trusted(path, os.O_RDONLY)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o6022 or not info.st_mode & 0o111
                or os.pread(fd, 4, 0) != b"\x7fELF"):
            raise OSError("expected a trusted executable ELF file without set-ID permissions")
        try:
            os.getxattr(fd, "security.capability")
        except OSError as error:
            if error.errno not in (errno.ENODATA, errno.ENOTSUP):
                raise
        else:
            raise OSError("miner must not have file capabilities")
    except BaseException:
        os.close(fd)
        raise
    return fd


def rootless_config(cfg: Config) -> Document:
    if errors := validate(cfg):
        raise ValueError("; ".join(errors))
    if not cfg.pool.host or not cfg.wallet:
        raise ValueError("mining requires a pool host and wallet")
    cpu: Document = {"enabled": True, "huge-pages": False}
    if cfg.cpu.mode == "spare-capped":
        cpu["max-threads-hint"] = cfg.cpu.max_threads_percent
    return {
        "autosave": False, "background": False, "colors": False, "syslog": False,
        "print-time": 60, "donate-level": cfg.donate_level,
        "pause-on-battery": False, "pause-on-active": 0,
        "randomx": {"1gb-pages": False, "rdmsr": False, "wrmsr": False, "numa": True},
        "cpu": cpu, "http": {"enabled": False},
        "pools": [{"url": f"{cfg.pool.host}:{cfg.pool.port}", "user": cfg.wallet,
                   "pass": cfg.pool.worker, "tls": cfg.pool.tls, "keepalive": True, "nicehash": False}],
    }


def config_fd(data: bytes) -> int:
    fd = os.memfd_create("surplushash-xmrig", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        with os.fdopen(os.dup(fd), "wb") as target:
            target.write(data)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS,
                    fcntl.F_SEAL_SEAL | fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK)
    except BaseException:
        os.close(fd)
        raise
    return fd


@dataclass(slots=True)
class Session:
    channel: socket.socket
    spawned: Event = field(default_factory=Event)
    process: subprocess.Popen[bytes] | None = None
    fenced: bool = False
    active: bool = False
    last_heartbeat: float = 0

    def fence(self) -> None:
        self.fenced = True
        self.active = False
        with suppress(OSError):
            self.channel.shutdown(socket.SHUT_RDWR)


class NamespaceMiner:
    def __init__(self, state: int, lock: int) -> None:
        if os.getuid() == 0 or os.geteuid() == 0:
            raise OSError("the rootless miner requires an unprivileged account")
        self.state, self.lock = state, lock
        self.guard = Lock()
        self.staged: tuple[Operation, Path, bytes] | None = None
        self.session: Session | None = None
        self.generation = 0

    def publish(self, cfg: Config, operation: Operation) -> None:
        with self.guard:
            generation = self.generation
        payload = json.dumps(rootless_config(cfg), allow_nan=False).encode()
        with self.guard:
            if generation != self.generation:
                raise OSError("operation was revoked during publication")
            self.staged = (operation, Path(cfg.xmrig.binary), payload)

    def start(self, operation: Operation, deadline: float, authorize: Callable[[], bool]) -> bool:
        with self.guard:
            staged, self.staged = self.staged, None
            if (staged is None or staged[0] != operation or self.session is not None
                    or time.monotonic() >= deadline or not self._marker_absent()):
                return False
            parent, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
            session = Session(parent)
            self.session = session

        success = False
        try:
            try:
                with child, ExitStack() as stack:
                    binary = open_binary(staged[1])
                    stack.callback(os.close, binary)
                    config = config_fd(staged[2])
                    stack.callback(os.close, config)
                    with self.guard:
                        if session.fenced or time.monotonic() >= deadline:
                            return False
                    fds = (child.fileno(), binary, config, self.state, self.lock)
                    launcher = Path(__file__).with_name("rootless_supervisor.py").resolve()
                    session.process = subprocess.Popen(
                        (sys.executable, "-I", "-S", "-B", str(launcher), *map(str, fds), str(deadline)),
                        pass_fds=fds, stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, cwd="/", start_new_session=True,
                    )
            finally:
                session.spawned.set()
            if receive(parent, deadline) != b"ready" or not authorize():
                return False
            with self.guard:
                if session.fenced or time.monotonic() >= deadline:
                    return False
                parent.send(struct.pack("!d", boottime()), socket.MSG_DONTWAIT)
            started = receive(parent, deadline) == b"started"
            with self.guard:
                success = started and not session.fenced and time.monotonic() < deadline
                session.active = success
            return success
        finally:
            if not success:
                with self.guard:
                    session.fence()

    def revoke(self) -> None:
        with self.guard:
            self.generation += 1
            self.staged = None
            if self.session is not None:
                self.session.fence()

    def stop(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        self.revoke()
        with self.guard:
            session = self.session
        if session is not None:
            if not session.spawned.wait(max(0, deadline - time.monotonic())):
                raise TimeoutError("namespace launch cancellation timed out")
            if session.process is not None:
                session.process.wait(timeout=max(0, deadline - time.monotonic()))
            with self.guard:
                if self.session is session:
                    session.channel.close()
                    self.session = None

    def _marker_absent(self) -> bool:
        try:
            os.stat(MARKER, dir_fd=self.state, follow_symlinks=False)
        except FileNotFoundError:
            return True
        except OSError:
            pass
        return False

    def empty(self) -> bool:
        with self.guard:
            session = self.session
            if session is not None and (not session.spawned.is_set() or
                    (session.process is not None and session.process.poll() is None)):
                return False
            return self._marker_absent()

    def heartbeat(self) -> bool:
        """Renew from the controller owner loop only."""
        with self.guard:
            session = self.session
            if session is None or not session.active:
                return True
            now = boottime()
            if now - session.last_heartbeat < 0.25:
                return True
            try:
                session.channel.send(struct.pack("!d", now), socket.MSG_DONTWAIT)
            except OSError:
                return False
            session.last_heartbeat = now
            return True
