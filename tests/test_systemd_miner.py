# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Regression coverage for the systemd miner adapter and its worker ordering."""

from pathlib import Path
from unittest.mock import Mock, call, patch

import pytest

from surplushash import config, systemd_miner
from surplushash.controller_io import Action, Completion, Generation, Job, Mode, Operation
from surplushash.hugepages import LeaseManager, Result
from surplushash.paths import SYSTEM_PATHS
from surplushash.runtime_jobs import Jobs
from surplushash.system_runtime import SystemHugepages

SYSTEMCTL = "/usr/bin/systemctl"
UNIT = "surplushash-xmrig.service"
SHOW_ACTIVE = (SYSTEMCTL, "show", UNIT, "--property=ActiveState", "--value")
SHOW_GROUP = (SYSTEMCTL, "show", UNIT, "--property=ActiveState,SubState,ControlGroup")


@pytest.mark.parametrize(("authorized", "active", "success"), [
    (False, "inactive", False),
    (True, "inactive", False),  # ExecCondition can skip the start.
    (True, "active", True),
])
def test_systemd_start_preserves_publication_authorization_and_activation_order(
    authorized: bool, active: str, success: bool,
) -> None:
    cfg = config.Config()
    op = Operation(Generation(7), Mode.MINE)
    completion: list[Completion] = []
    trace = Mock()
    trace.authorize.return_value = authorized
    trace.checked.side_effect = ("", active)
    with (
        patch.object(systemd_miner, "publish", trace.publish),
        patch.object(systemd_miner, "checked", trace.checked),
        patch.object(LeaseManager, "reserve_after_authorization", trace.reserve),
    ):
        backend = systemd_miner.SystemdMiner(clock=lambda: 0.0)
        jobs = Jobs(cfg, lambda callback: callback(), backend=backend, clock=lambda: 0.0,
                    resources=SystemHugepages(cfg, SYSTEM_PATHS, backend))
        try:
            jobs.vacant_epoch = jobs.epoch
            jobs.authorize = trace.authorize
            jobs.finish = completion.append
            job = Job(Action.START, op, deadline=5.0)
            jobs.perform(job, jobs.epoch)
            assert jobs.watched == (op if success else None)
            assert completion == [Completion(job, success)]
        finally:
            jobs.close()

    expected = [call.publish(cfg, 7, "mine", paths=SYSTEM_PATHS), call.authorize(op)]
    if authorized:
        expected += [
            call.reserve(cfg.hugepages.enabled, None, cfg.hugepages.pages, authorized=True),
            call.authorize(op),
            call.checked((SYSTEMCTL, "start", UNIT), 3),
            call.checked(SHOW_ACTIVE, 1),
        ]
    assert trace.mock_calls == expected


@pytest.mark.parametrize(("events", "procs", "empty"), [
    ("populated 0\n", "", True),
    ("populated 1\n", "", False),  # Populated descendant, no direct processes.
    ("populated 0\n", "42\n", False),
    ("populated 0\npopulated 0\n", "", False),
    (None, "", False),
])
def test_systemd_stop_requires_recursive_empty_proof_before_cleanup(
    tmp_path: Path, events: str | None, procs: str, empty: bool,
) -> None:
    group = tmp_path / "system.slice" / UNIT
    group.mkdir(parents=True)
    if events is not None:
        (group / "cgroup.events").write_text(events)
    (group / "cgroup.procs").write_text(procs)
    completion: list[Completion] = []
    trace = Mock()
    trace.checked.side_effect = ("", f"ActiveState=deactivating\nSubState=stop\nControlGroup=/system.slice/{UNIT}")
    trace.cleanup.return_value = Result("idle")
    times = iter((1.0, 2.0, 3.0))
    with (
        patch.object(systemd_miner, "CGROUP_ROOT", tmp_path),
        patch.object(systemd_miner, "checked", trace.checked),
        patch.object(LeaseManager, "cleanup", trace.cleanup),
    ):
        cfg = config.Config()
        backend = systemd_miner.SystemdMiner(clock=lambda: 0.0)
        jobs = Jobs(cfg, lambda callback: callback(), backend=backend, clock=lambda: next(times),
                    resources=SystemHugepages(cfg, SYSTEM_PATHS, backend))
        try:
            jobs.finish = completion.append
            job = Job(Action.STOP, Operation(Generation(7), Mode.MINE), deadline=5.0)
            jobs.perform(job, jobs.epoch)
        finally:
            jobs.close()

    expected = [call.checked((SYSTEMCTL, "stop", UNIT), 3), call.checked(SHOW_GROUP, 1)]
    if empty:
        expected.append(call.cleanup())
    assert trace.mock_calls == expected
    assert completion == [Completion(job, empty, empty, 2.0 if empty else None, 3.0 if empty else None)]


@pytest.mark.parametrize(("reply", "empty"), [
    ("ActiveState=inactive\nSubState=dead\nControlGroup=", True),
    ("ActiveState=failed\nSubState=failed\nControlGroup=", True),
    ("ActiveState=activating\nSubState=start\nControlGroup=", False),
    ("ActiveState=inactive\nSubState=dead", False),
    ("ActiveState=active\nControlGroup=/../other", False),
    (OSError("systemd unavailable"), False),
])
def test_systemd_empty_proof_handles_manager_states(reply: str | OSError, empty: bool) -> None:
    with patch.object(systemd_miner, "checked", side_effect=[reply]) as checked:
        assert systemd_miner.SYSTEMD_MINER.empty() is empty
    checked.assert_called_once_with(SHOW_GROUP, 1)


def test_systemd_start_enforces_exact_operation_and_shared_deadline() -> None:
    now = 1.0
    backend = systemd_miner.SystemdMiner(clock=lambda: now)
    operation = Operation(Generation(7), Mode.MINE)

    def checked(argv: tuple[str, ...], timeout: float) -> str:
        nonlocal now
        assert argv == (SYSTEMCTL, "start", UNIT)
        assert timeout == 0.25
        now = 1.25
        return ""

    with patch.object(systemd_miner, "publish"), patch.object(systemd_miner, "checked", side_effect=checked) as command:
        backend.publish(config.Config(), operation)
        assert not backend.start(Operation(Generation(8), Mode.MINE), 1.25, lambda: True)
        assert not backend.start(operation, 1.0, lambda: True)
        command.assert_not_called()
        assert not backend.start(operation, 1.25, lambda: True)
        command.assert_called_once()
