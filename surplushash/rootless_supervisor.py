# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Independent watchdog for one miner in a fresh Linux PID namespace."""

from __future__ import annotations

import ctypes
import os
import select
import signal
import socket
import struct
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Final

MARKER: Final = "workload.pending"
LEASE_SECONDS: Final = 2.0
LAUNCH_WINDOW: Final = 0.5
CLONE_NEWUSER: Final = 0x10000000
CLONE_NEWPID: Final = 0x20000000
PR_SET_PDEATHSIG: Final = 1
PR_SET_NO_NEW_PRIVS: Final = 38
LIBC = ctypes.CDLL(None, use_errno=True)
POLL_CLOSED: Final = select.POLLHUP | select.POLLERR | select.POLLNVAL | select.POLLRDHUP


def boottime() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def checked(result: int) -> None:
    if result != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))


def namespaced() -> None:
    uid, gid = os.geteuid(), os.getegid()
    if not uid or os.getuid() != uid or os.getgid() != gid:
        raise OSError("the namespace supervisor requires an unprivileged account")
    checked(LIBC.unshare(CLONE_NEWUSER | CLONE_NEWPID))
    Path("/proc/self/uid_map").write_text(f"{uid} {uid} 1\n")
    Path("/proc/self/setgroups").write_text("deny\n")
    Path("/proc/self/gid_map").write_text(f"{gid} {gid} 1\n")
    checked(LIBC.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))
    # Clear both 32-bit words of permitted, effective and inheritable caps.
    header = (ctypes.c_uint32 * 2)(0x20080522, 0)
    caps = (ctypes.c_uint32 * 6)()
    checked(LIBC.capset(ctypes.byref(header), ctypes.byref(caps)))


def closed(channel: socket.socket) -> bool:
    poller = select.poll()
    poller.register(channel, POLL_CLOSED)
    return bool(poller.poll(0))


def receive(channel: socket.socket, deadline: float) -> bytes:
    readable, _, _ = select.select([channel], [], [], max(0, deadline - time.monotonic()))
    if readable and not closed(channel) and time.monotonic() < deadline:
        return channel.recv(32)
    return b""


def exec_miner(channel: socket.socket, gate: socket.socket, exec_status: int,
               binary: int, config: int, deadline: float) -> None:
    try:
        # Parent can open the gate only after this handshake. If it dies
        # before the death signal is armed, the child sees EOF at the gate.
        checked(LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0))
        if os.getpid() != 1:
            raise OSError("miner must enter a new PID namespace")
        gate.send(b"ready")
        launch = receive(gate, deadline)
        if len(launch) != 8:
            raise OSError("operation revoked before exec")
        issued, = struct.unpack("!d", launch)
        gate.close()
        os.set_inheritable(config, True)
        os.nice(19)
        if (time.monotonic() >= deadline or not 0 <= boottime() - issued < LAUNCH_WINDOW
                or closed(channel)):
            raise OSError("operation expired before exec")
        os.execve(binary, ("xmrig", "--config", f"/proc/self/fd/{config}"),
                  {"LANG": "C", "LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    finally:
        # CLOEXEC closes the status pipe on successful exec. Any Python
        # failure writes a byte before exiting.
        with suppress(OSError):
            os.write(exec_status, b"!")
        os._exit(1)


class Child:
    """Track our unreaped child until the namespace has been destroyed."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.reaped = False

    def exited(self) -> bool:
        if not self.reaped:
            self.reaped = os.waitpid(self.pid, os.WNOHANG)[0] == self.pid
        return self.reaped

    def stop(self) -> None:
        if not self.reaped:
            # The PID cannot be reused until this parent reaps the child.
            with suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
            self.reaped = True


def watch(channel: socket.socket, child: Child, exec_status: int, binary: int,
          deadline: float, expires: float) -> None:
    started = False
    while not child.exited() and not closed(channel) and boottime() < expires:
        if not started and time.monotonic() >= deadline:
            return
        inputs: list[socket.socket | int] = [channel]
        if not started:
            inputs.append(exec_status)
        readable, _, _ = select.select(inputs, [], [], 0.05)
        if channel in readable:
            packet = channel.recv(32)
            if len(packet) != 8:
                return
            stamp, = struct.unpack("!d", packet)
            now = boottime()
            if now >= expires or not 0 < stamp <= now:
                return
            expires = max(expires, stamp + LEASE_SECONDS)
        if not started and exec_status in readable:
            if (os.read(exec_status, 1) or child.exited() or time.monotonic() >= deadline
                    or boottime() >= expires or closed(channel)):
                return
            try:
                if not os.path.samestat(os.stat(f"/proc/{child.pid}/exe"), os.fstat(binary)):
                    return
            except OSError:
                return
            channel.send(b"started")
            started = True


def mark_workload(state: int) -> None:
    # Publish only a complete boot ID. A crash before publication cannot
    # leave a child behind because the namespace init has yet to be forked.
    staging = ".workload.preparing"
    with suppress(FileNotFoundError):
        os.unlink(staging, dir_fd=state)
    fd = os.open(staging, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600,
                 dir_fd=state)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(Path("/proc/sys/kernel/random/boot_id").read_bytes())
            target.flush()
            os.fsync(target.fileno())
        os.link(staging, MARKER, src_dir_fd=state, dst_dir_fd=state, follow_symlinks=False)
    finally:
        os.unlink(staging, dir_fd=state)
    os.fsync(state)


def supervise(channel: socket.socket, binary: int, config: int, state: int,
              lock: int, deadline: float) -> None:
    for fd in (channel.fileno(), binary, config, state, lock):
        os.set_inheritable(fd, False)
    namespaced()
    if closed(channel) or time.monotonic() >= deadline:
        return
    mark_workload(state)
    child: Child | None = None
    try:
        parent_gate, child_gate = socket.socketpair(type=socket.SOCK_SEQPACKET)
        with parent_gate, child_gate:
            status_r, status_w = os.pipe2(os.O_CLOEXEC)
            try:
                try:
                    pid = os.fork()
                    if pid == 0:
                        try:
                            parent_gate.close()
                            os.close(status_r)
                            os.close(state)
                            os.close(lock)
                            exec_miner(channel, child_gate, status_w, binary, config, deadline)
                        finally:
                            os._exit(1)
                    child = Child(pid)
                finally:
                    os.close(status_w)
                child_gate.close()
                timeout = max(0, deadline - time.monotonic())
                readable, _, _ = select.select([parent_gate, channel], [], [], timeout)
                if (parent_gate not in readable or parent_gate.recv(32) != b"ready"
                        or closed(channel) or time.monotonic() >= deadline):
                    return
                channel.send(b"ready")
                launch = receive(channel, deadline)
                if len(launch) != 8:
                    return
                issued, = struct.unpack("!d", launch)
                if not 0 <= boottime() - issued < LAUNCH_WINDOW:
                    return
                parent_gate.send(launch)
                watch(channel, child, status_r, binary, deadline, issued + LEASE_SECONDS)
            finally:
                os.close(status_r)
    finally:
        if child is not None:
            child.stop()
        os.unlink(MARKER, dir_fd=state)
        os.fsync(state)


def main() -> int:
    try:
        connection, binary, config, state, lock = map(int, sys.argv[1:6])
        with socket.socket(fileno=connection) as channel:
            supervise(channel, binary, config, state, lock, float(sys.argv[6]))
    except (OSError, ValueError, IndexError) as error:
        print(f"surplushash: namespace supervisor: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
