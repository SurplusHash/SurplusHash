# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

import os
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from surplushash.config import Config, Pool
from surplushash.controller_io import Generation, Mode, Operation
from surplushash.rootless_miner import NamespaceMiner, rootless_config
from surplushash.rootless_runtime import recover_marker
from surplushash.rootless_supervisor import MARKER, Child, watch


def test_revoke_fences_a_start_waiting_for_authorization(tmp_path: Path) -> None:
    entered = Event()
    release = Event()
    authorize = Mock(side_effect=lambda: entered.set() or release.wait(3))
    peer: socket.socket | None = None

    def launched(_args: object, *, pass_fds: tuple[int, ...], **_kwargs: object) -> Mock:
        nonlocal peer
        peer = socket.socket(fileno=os.dup(pass_fds[0]))
        peer.settimeout(3)
        peer.send(b"ready")
        return Mock()

    def devnull(_value: object) -> int:
        return os.open(os.devnull, os.O_RDONLY)

    state = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        backend = NamespaceMiner(state, state)
        operation = Operation(Generation(1), Mode.MINE)
        backend.publish(Config(wallet="fixture", pool=Pool(host="pool.invalid")), operation)
        with (
            patch("surplushash.rootless_miner.open_binary", side_effect=devnull),
            patch("surplushash.rootless_miner.config_fd", side_effect=devnull),
            patch("surplushash.rootless_miner.subprocess.Popen", side_effect=launched),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            result = pool.submit(backend.start, operation, time.monotonic() + 4, authorize)
            try:
                assert entered.wait(2)
                backend.stop(1)
                assert peer is not None
                with peer:
                    assert peer.recv(32) == b""
                assert backend.empty()
            finally:
                release.set()
            assert result.result(timeout=2) is False
    finally:
        os.close(state)


def test_same_boot_marker_blocks_recovery(tmp_path: Path) -> None:
    state = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    marker = tmp_path / MARKER
    marker.touch(mode=0o600)
    try:
        marker.write_bytes(Path("/proc/sys/kernel/random/boot_id").read_bytes())
        with pytest.raises(OSError, match="termination is unproven"):
            recover_marker(state)
        assert marker.is_file()
        marker.write_text(str(uuid4()))
        recover_marker(state)
        assert not marker.exists()
    finally:
        os.close(state)


def test_waited_child_is_never_signalled() -> None:
    child = Child(123)
    with (
        patch("surplushash.rootless_supervisor.os.waitpid", return_value=(123, 0)),
        patch("surplushash.rootless_supervisor.os.kill") as kill,
    ):
        assert child.exited()
        child.stop()
    kill.assert_not_called()


def test_expired_watchdog_lease_rejects_queued_heartbeat() -> None:
    left, right = socket.socketpair(type=socket.SOCK_SEQPACKET)
    status_read, status_write = os.pipe()
    try:
        with left, right:
            right.send(struct.pack("!d", 3.0))
            child = Mock()
            child.exited.return_value = False
            with patch("surplushash.rootless_supervisor.boottime", side_effect=[3.5, 4.1]):
                watch(left, child, status_read, -1, time.monotonic() + 3, 4.0)
    finally:
        os.close(status_read)
        os.close(status_write)


def test_rootless_render_disables_hugepages_msr_and_http() -> None:
    rendered = rootless_config(Config(wallet="fixture", pool=Pool(host="pool.invalid")))
    assert rendered["cpu"] == {"enabled": True, "huge-pages": False}
    assert isinstance(rendered["randomx"], dict)
    assert rendered["randomx"]["rdmsr"] is rendered["randomx"]["wrmsr"] is False
    assert rendered["http"] == {"enabled": False}
