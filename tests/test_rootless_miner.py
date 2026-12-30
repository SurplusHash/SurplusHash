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
from surplushash.controller_io import Generation, Operation
from surplushash.rootless_miner import NamespaceMiner, rootless_config
from surplushash.rootless_runtime import main as rootless_main
from surplushash.rootless_runtime import recover_marker
from surplushash.rootless_supervisor import MARKER, Child, namespaced, watch


@pytest.mark.parametrize(("uid", "euid"), [(0, 1000), (1000, 0), (0, 0)])
def test_rootless_controller_rejects_host_root_before_opening_directory(uid: int, euid: int) -> None:
    with (
        patch("surplushash.rootless_runtime.os.getuid", return_value=uid),
        patch("surplushash.rootless_runtime.open_trusted") as open_directory,
    ):
        assert rootless_main(["--directory", "/unused", "run"], geteuid=lambda: euid) == 2
    open_directory.assert_not_called()


@pytest.mark.parametrize(("uid", "euid"), [(0, 1000), (1000, 0), (0, 0)])
def test_rootless_miner_rejects_host_root(uid: int, euid: int) -> None:
    with (
        patch("surplushash.rootless_miner.os.getuid", return_value=uid),
        patch("surplushash.rootless_miner.os.geteuid", return_value=euid),
        pytest.raises(OSError, match="unprivileged account"),
    ):
        NamespaceMiner(-1, -1)


@pytest.mark.parametrize(("uid", "euid"), [(0, 1000), (1000, 0), (0, 0)])
def test_namespace_supervisor_rejects_host_root_before_unshare(uid: int, euid: int) -> None:
    with (
        patch("surplushash.rootless_supervisor.os.getuid", return_value=uid),
        patch("surplushash.rootless_supervisor.os.geteuid", return_value=euid),
        patch("surplushash.rootless_supervisor.LIBC") as libc,
        pytest.raises(OSError, match="unprivileged account"),
    ):
        namespaced()
    libc.unshare.assert_not_called()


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
        operation = Operation(Generation(1))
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


@pytest.mark.parametrize("kind", ["permissions", "symlink", "fifo"])
def test_controller_refuses_unsafe_config(tmp_path: Path, kind: str) -> None:
    from surplushash.rootless_runtime import run

    if not os.getuid() or not os.geteuid():
        pytest.skip("requires an unprivileged account")
    source = tmp_path / "config.toml"
    if kind == "permissions":
        source.touch(mode=0o644)
    elif kind == "symlink":
        target = tmp_path / "config-target"
        target.touch(mode=0o600)
        source.symlink_to(target)
    else:
        os.mkfifo(source, mode=0o600)
    state = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with patch("surplushash.rootless_runtime.runtime.run") as runtime, pytest.raises(OSError):
            run(tmp_path, state)
        runtime.assert_not_called()
    finally:
        os.close(state)


def test_cli_refuses_nonprivate_deployment(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    if not os.getuid() or not os.geteuid():
        pytest.skip("requires an unprivileged account")
    tmp_path.chmod(0o750)
    assert rootless_main(["--directory", str(tmp_path), "run"]) == 1
    assert "mode 0700" in capsys.readouterr().err
