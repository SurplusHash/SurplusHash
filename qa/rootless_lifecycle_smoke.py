# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise real rootless process supervision using only a bounded ELF fixture."""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import ExitStack, suppress
from pathlib import Path
from uuid import uuid4

SOURCE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE), str(SOURCE / "surplushash/runtime-deps.zip")]

from surplushash.config import Config, Pool, Xmrig  # noqa: E402
from surplushash.controller_io import Generation, Mode, Operation  # noqa: E402
from surplushash.rootless_miner import NamespaceMiner, open_trusted  # noqa: E402
from surplushash.rootless_runtime import recover_marker, run  # noqa: E402
from surplushash.rootless_supervisor import MARKER  # noqa: E402

TIMEOUT = 8.0


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def wait_until(check: Callable[[], bool], description: str) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError(description)
        time.sleep(0.025)


def process_stat(pid: int) -> tuple[str, str] | None:
    """Read process state and start time as seen from the host proc mount."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return None
    return fields[0], fields[19]


class Process:
    def __init__(self, pid: int) -> None:
        info = process_stat(pid)
        if info is None or info[0] == "Z":
            raise RuntimeError(f"reported process {pid} is already dead")
        self.pid, self.start = pid, info[1]

    def alive(self) -> bool:
        info = process_stat(self.pid)
        return info is not None and info[1] == self.start and info[0] != "Z"

    def send(self, signum: int) -> None:
        if self.alive():
            with suppress(ProcessLookupError):
                os.kill(self.pid, signum)


def controller(state_path: Path, binary: Path, scenario: str) -> None:
    stopping = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    with ExitStack() as stack:
        state = open_trusted(state_path, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, state)
        lock = os.open("instance.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=state)
        stack.callback(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover_marker(state)
        backend = NamespaceMiner(state, lock)
        operation = Operation(Generation(1), Mode.MINE)
        backend.publish(Config(wallet="fixture", pool=Pool(host="fixture.invalid"),
                               xmrig=Xmrig(binary=str(binary))), operation)

        def authorize() -> bool:
            if scenario == "revoked":
                require((state_path / MARKER).is_file(), "watchdog never reached launch gate")
                backend.revoke()
                print("revoked", flush=True)
            return True

        try:
            active = backend.start(operation, time.monotonic() + TIMEOUT, authorize)
            require(active == (scenario != "revoked"), "unexpected backend activation result")
            if active:
                session = backend.session
                assert session is not None and session.process is not None
                print(f"watchdog {session.process.pid}", flush=True)
                deadline = time.monotonic() + 2 * TIMEOUT
                while not stopping and time.monotonic() < deadline and backend.heartbeat():
                    time.sleep(0.05)
        finally:
            backend.stop(TIMEOUT)
        require(backend.empty() == (scenario != "watchdog-kill"), "unexpected backend empty state")


def startup_refuses(state_path: Path, message: str) -> None:
    state = open_trusted(state_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            run(state_path, state)
        except OSError as error:
            require(message in str(error), f"unexpected startup failure: {error}")
        else:
            raise RuntimeError("rootless startup unexpectedly succeeded")
    finally:
        os.close(state)


def records(log: Path) -> dict[str, list[int]]:
    result = {}
    for line in log.read_text().splitlines():
        if not line.strip():
            continue
        role, *fields = line.split()
        if role in {"miner", "child", "session", "watchdog", "revoked"} and all(
            field.isdecimal() for field in fields
        ):
            result[role] = list(map(int, fields))
    return result


def exercise(work: Path, state: Path, binary: Path, scenario: str) -> None:
    log = work / "controller.log"
    marker = state / MARKER
    watchdog: Process | None = None
    descendants: list[Process] = []
    with log.open("wb") as output:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", __file__, "--controller",
             str(state), str(binary), scenario],
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            if scenario == "revoked":
                require(proc.wait(timeout=2 * TIMEOUT) == 0, "revocation controller failed")
                report = records(log)
                require("revoked" in report and "miner" not in report and not marker.exists(),
                        "revoked operation executed or left a workload marker")
                return

            expected = {"miner", "child", "session", "watchdog"}

            def ready() -> bool:
                require(proc.poll() is None, "controller exited before fixture was ready")
                return expected <= records(log).keys()

            wait_until(ready, "fixture activation or descendant creation timed out")
            report = records(log)
            miner_pid, namespace_pid, uid = report["miner"]
            child_pid, child_namespace_pid, child_session = report["child"]
            session_pid, session_namespace_pid, session_id = report["session"]
            watchdog = Process(report["watchdog"][0])
            descendants = [Process(pid) for pid in (miner_pid, child_pid, session_pid)]
            require(namespace_pid == 1 and miner_pid != 1 and uid == os.geteuid(),
                    "wrong PID namespace or effective identity")
            require(child_namespace_pid > 1 and session_namespace_pid > 1
                    and child_session != child_namespace_pid and session_id == session_namespace_pid,
                    "fixture did not create both descendant types")
            require(marker.read_text() == Path("/proc/sys/kernel/random/boot_id").read_text(),
                    "activation did not publish the current boot marker")
            startup_refuses(state, "already active")

            if scenario == "normal":
                proc.terminate()
            elif scenario == "controller-stop":
                proc.send_signal(signal.SIGSTOP)
            elif scenario == "controller-kill":
                # Hold the watchdog at a known point to check that its inherited
                # lock survives the controller's death, then let it observe EOF.
                watchdog.send(signal.SIGSTOP)
                proc.kill()
                require(proc.wait(timeout=TIMEOUT) == -signal.SIGKILL, "controller was not killed")
                startup_refuses(state, "already active")
                watchdog.send(signal.SIGCONT)
            else:
                watchdog.send(signal.SIGKILL)

            wait_until(lambda: not any(child.alive() for child in descendants),
                       f"{scenario} left a live namespace process")
            wait_until(lambda: not watchdog.alive(), f"{scenario} left a live watchdog")
            if scenario == "controller-stop":
                # Death was observed while the controller remained stopped.
                require(proc.poll() is None, "controller exited instead of remaining stopped")
                proc.terminate()
                proc.send_signal(signal.SIGCONT)
            if scenario != "controller-kill":
                require(proc.wait(timeout=TIMEOUT) == 0, "controller cleanup failed")
            require(marker.exists() == (scenario == "watchdog-kill"), "wrong restart marker state")
        except Exception as error:
            raise RuntimeError(f"{scenario}: {error}\n{log.read_text()}") from error
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=TIMEOUT)
            if watchdog is not None:
                watchdog.send(signal.SIGCONT)
                wait_until(lambda: not watchdog.alive(), "watchdog did not exit during cleanup")
            wait_until(lambda: not any(child.alive() for child in descendants),
                       "fixture did not exit during cleanup")


def main() -> None:
    if len(sys.argv) == 5 and sys.argv[1] == "--controller":
        controller(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True, help="physical private scratch directory")
    parser.add_argument("--fixture", type=Path, required=True, help="compiled rootless_workload.c")
    args = parser.parse_args()
    if os.getuid() == 0 or os.geteuid() == 0:
        parser.error("run as the dedicated unprivileged account")
    scratch_fd = open_trusted(args.scratch, os.O_RDONLY | os.O_DIRECTORY)
    try:
        meta = os.fstat(scratch_fd)
        require(meta.st_uid == os.geteuid() and meta.st_mode & 0o777 == 0o700,
                "scratch must be owned by this user with mode 0700")
    finally:
        os.close(scratch_fd)
    with tempfile.TemporaryDirectory(prefix="lifecycle-", dir=args.scratch) as temporary:
        work = Path(temporary)
        state = work / "state"
        state.mkdir(mode=0o700)
        for scenario in ("revoked", "normal", "controller-stop", "controller-kill", "watchdog-kill"):
            exercise(work, state, args.fixture, scenario)
            print(f"PASS {scenario}", flush=True)
        startup_refuses(state, "restart after reboot")
        # Simulate the marker from an earlier boot only in this test's scratch state.
        (state / MARKER).write_text(f"{uuid4()}\n")
        exercise(work, state, args.fixture, "normal")
        print("PASS same-boot refusal and prior-boot recovery", flush=True)


if __name__ == "__main__":
    main()
