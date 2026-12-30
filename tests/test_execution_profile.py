# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Exercise real controller assembly using a private deployment and fake miner."""

import os
import time
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from threading import Event, Thread
from typing import NoReturn
from unittest.mock import Mock, patch

import pytest

from surplushash import config, ipc, runtime
from surplushash.controller_io import Action, Completion, Generation, Job, Mode, Operation
from surplushash.deployment import Tree
from surplushash.execution import ExecutionProfile
from surplushash.miner_backend import BackendCapabilities
from surplushash.paths import SYSTEM_PATHS, UNIT_CONTROLLER, UNIT_MINER, DeploymentPaths
from surplushash.power import Evidence
from surplushash.runtime_jobs import Jobs


class FakeMiner:
    capabilities = BackendCapabilities(hugepage_leases=False)

    def __init__(self, path: Path, clock: Callable[[], float] = time.monotonic) -> None:
        self.path = path
        self.clock = clock
        self.published: Operation | None = None
        self.events: list[str] = []
        self.before_activation: Callable[[], None] = lambda: None
        self.running = Event()
        self.provable = True

    def publish(self, cfg: config.Config, operation: Operation) -> None:
        self.events.append("publish")
        self.published = operation
        self.path.write_text(cfg.xmrig.binary)

    def start(self, operation: Operation, deadline: float, authorize: Callable[[], bool]) -> bool:
        self.events.append("start-request")
        self.before_activation()
        if (self.published != operation or self.clock() >= deadline or not authorize()
                or self.clock() >= deadline):
            return False
        self.events.append("activate")
        self.running.set()
        return True

    def stop(self, timeout: float) -> None:
        assert timeout > 0
        self.events.append("stop")
        self.published = None
        self.running.clear()

    def empty(self) -> bool:
        self.events.append("proof")
        return self.provable and not self.running.is_set()


class FakeLifecycle:
    def __init__(self, path: Path, events: list[str]) -> None:
        self.path = path
        self.events = events
        self.notified = Event()

    def ready(self) -> None:
        assert self.path.is_socket()
        self.events.append("ready")
        self.notified.set()

    def worker_shutdown_failed(self) -> NoReturn:
        pytest.fail("worker shutdown failed")


@pytest.mark.parametrize("mode", ["normal", "unproven", "manual-pause"])
def test_run_uses_private_profile_for_start_and_shutdown(tmp_path: Path, mode: str) -> None:
    paths = DeploymentPaths(
        config_dir=tmp_path / "cfg", state_dir=tmp_path / "state", ipc_dir=tmp_path / "control",
        miner_run_dir=tmp_path / "miner", app_dir=tmp_path / "app", launcher=tmp_path / "cli",
        unit_dir=tmp_path / "units", miner_binary=tmp_path / "bin/xmrig",
    )
    for directory in (paths.config_dir, paths.state_dir, paths.ipc_dir, paths.miner_run_dir):
        directory.mkdir(mode=0o700)
    paths.config_file.write_text(
        "[gaming]\nenabled=false\n[controller]\nmin_dwell_seconds=0\n[hugepages]\nenabled=true\n",
    )
    if mode == "manual-pause":
        state = runtime.BlockerState(paths.state_file)
        _ = state.set("manual", "operator pause", "test")

    miner = FakeMiner(paths.operation_spec)
    lifecycle = FakeLifecycle(paths.control_socket, miner.events)
    ownership = ipc.SocketOwnership(Tree(tmp_path, os.geteuid()), os.getegid())
    stop = Event()
    replies: list[ipc.Document] = []

    def cleanup(selected: DeploymentPaths, backend: object) -> int:
        assert selected is paths and backend is miner
        assert miner.events[-2:] == ["stop", "proof"]
        assert not miner.running.is_set()
        miner.events.append("cleanup")
        selected.operation_spec.unlink(missing_ok=True)
        return 0

    profile = ExecutionProfile(paths, miner, lifecycle, os.geteuid(),
                               partial(ipc.serve, ownership=ownership), cleanup)

    def client() -> None:
        try:
            ready = lifecycle.notified if mode == "manual-pause" else miner.running
            if ready.wait(4):
                replies.append(ipc.call({"cmd": "status"}, path=paths.control_socket))
        finally:
            miner.provable = mode != "unproven"
            stop.set()

    monitor = Mock()
    battery: Future[bool] = Future()
    battery.set_result(False)
    monitor.backend.query.return_value = battery
    monitor.run.side_effect = lambda stop, _emit: stop.wait()
    client_thread = Thread(target=client)
    with (
        patch.object(runtime.power, "PowerMonitor", return_value=monitor),
        patch.object(runtime.power, "read_sysfs", side_effect=lambda _root, now: (
            Evidence(False, now), Evidence(False, now), True, 0.0,
        )),
        patch.object(runtime.thermal, "find_sensor", return_value=None),
        patch("surplushash.systemd_miner.checked", side_effect=AssertionError("systemctl")),
        patch("surplushash.systemd.notify_ready", side_effect=AssertionError("systemd notification")),
        patch("surplushash.system_runtime.LeaseManager", side_effect=AssertionError("hugepage access")),
    ):
        client_thread.start()
        try:
            assert runtime.run(profile=profile, stop_event=stop) == 0
        finally:
            stop.set()
            client_thread.join(timeout=5)

    assert replies and replies[0]["ok"] is True
    assert not paths.control_socket.exists()
    if mode == "manual-pause":
        assert "publish" not in miner.events
        assert "manual" in runtime.BlockerState(paths.state_file).active()
    else:
        assert miner.events.index("ready") < miner.events.index("activate")
        assert miner.events.index("stop") < miner.events.index("proof") < miner.events.index("publish")
        assert miner.events.count("activate") == 1
    if mode == "unproven":
        assert "cleanup" not in miner.events
        assert paths.operation_spec.read_text() == str(paths.miner_binary)
    else:
        assert miner.events[-1] == "cleanup"
        assert not paths.operation_spec.exists()


@pytest.mark.parametrize("failure", ["no-proof", "denied", "revoked", "expired"])
def test_worker_requires_stop_proof_and_current_operation_authority(tmp_path: Path, failure: str) -> None:
    now = 0.0

    def clock() -> float:
        return now

    miner = FakeMiner(tmp_path / "operation", clock)
    jobs = Jobs(config.Config(), lambda callback: callback(), backend=miner, clock=clock)
    results: list[Completion] = []
    operation = Operation(Generation(1), Mode.MINE)

    def change_before_activation() -> None:
        nonlocal now
        if failure == "revoked":
            jobs.cancel()
        elif failure == "expired":
            now = 5.0

    miner.before_activation = change_before_activation
    miner.provable = failure != "no-proof"
    jobs.authorize = lambda selected: selected == operation and failure != "denied"
    jobs.finish = results.append
    try:
        jobs.perform(Job(Action.STOP, operation, 5.0), jobs.epoch)
        now = 1.0
        jobs.perform(Job(Action.START, operation, 5.0, now), jobs.epoch)
        assert not results[-1].success
        assert not miner.running.is_set()
        assert jobs.published() is None
        if failure == "no-proof":
            assert miner.events == ["stop", "proof"]
        elif failure == "denied":
            assert "start-request" not in miner.events
        else:
            assert miner.events[-1] == "start-request"
    finally:
        jobs.close()


def test_system_profile_addresses_and_unit_names() -> None:
    assert SYSTEM_PATHS.config_file == Path("/etc/surplushash/config.toml")
    assert SYSTEM_PATHS.state_file == Path("/var/lib/surplushash/state.json")
    assert SYSTEM_PATHS.control_socket == Path("/run/surplushash/ipc/control.sock")
    assert SYSTEM_PATHS.operation_spec == Path("/run/surplushash-miner/private/operation.json")
    assert SYSTEM_PATHS.benchmark_config == Path("/run/surplushash-miner/private/benchmark.json")
    assert SYSTEM_PATHS.miner_runtime_config == Path("/etc/surplushash/xmrig.runtime.json")
    assert SYSTEM_PATHS.miner_binary == Path("/opt/xmrig/current/xmrig")
    assert SYSTEM_PATHS.app_dir == Path("/opt/surplushash")
    assert SYSTEM_PATHS.launcher == Path("/usr/local/bin/surplushash")
    assert SYSTEM_PATHS.unit_dir == Path("/etc/systemd/system")
    assert (UNIT_CONTROLLER, UNIT_MINER) == ("surplushash.service", "surplushash-xmrig.service")


def test_profile_ipc_refuses_symlinked_ancestor(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(target, target_is_directory=True)
    identity = ipc.SocketOwnership(Tree(tmp_path, os.geteuid()), os.getegid())
    handler = Mock(side_effect=AssertionError("unexpected handler call"))
    with pytest.raises(ipc.IPCError):
        ipc.serve(tmp_path / "link/control.sock", handler, Event(), ownership=identity)
    assert list(target.iterdir()) == []
    assert target.stat().st_mode & 0o777 == 0o700
