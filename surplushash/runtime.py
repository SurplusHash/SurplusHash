# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Production controller assembly: safety callbacks outrank IPC/job completions."""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from types import FrameType
from typing import Final, final

from . import config, ipc, power, thermal
from .controller import Controller
from .controller_io import Generation, Observation, Ports, SampleId
from .external_policy import PollWorkers
from .gaming_scan import ScanResult, scan_steam_games
from .rootless_miner import NamespaceMiner
from .runtime_jobs import Jobs
from .state import BlockerState

LOGGER: Final = logging.getLogger(__name__)
GAMING_POLL_SECONDS: Final = 1.0
SHUTDOWN_WORKER_GRACE_SECONDS: Final = 12.0


def _discard_gaming(_result: ScanResult, _epoch: int) -> None:
    return


@final
class Providers:
    def __init__(self, cfg: config.Config, enqueue: Callable[[Callable[[], None]], None], *,
                 gaming_scan: Callable[[], ScanResult] = scan_steam_games,
                 gaming_sink: Callable[[ScanResult, int], None] | None = None) -> None:
        self.cfg, self.enqueue = cfg, enqueue
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="observation")
        self.gaming_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gaming-guard")
        self.queries = ThreadPoolExecutor(max_workers=8, thread_name_prefix="guard-query")
        self.monitor = power.PowerMonitor()
        self.guard = thermal.ThermalGuard(cfg.thermal.enabled, cfg.thermal.pause_c, cfg.thermal.resume_c,
                                          thermal.find_sensor(Path("/sys/class/hwmon")))
        self.guard_lock = threading.Lock()
        self.finish: Callable[[Observation], None] = lambda _: None
        self.gaming_enabled = cfg.gaming.enabled
        self.gaming_result: ScanResult | None = None
        self.gaming_scan = gaming_scan
        self.gaming_busy = False
        self.gaming_sink = gaming_sink if gaming_sink is not None else _discard_gaming

    @property
    def gaming_blocked(self) -> bool:
        result = self.gaming_result
        return self.gaming_enabled and (result is None or result.decision != "CLEAR"
                                       or not result.fresh(time.monotonic()))

    def temperature(self) -> bool:
        with self.guard_lock:
            return self.guard.poll().active

    def request(self, sample: SampleId, deadline: float) -> None:
        _ = self.worker.submit(self.collect, sample, deadline)

    def request_gaming(self, epoch: int) -> None:
        """Dedicated bounded priority query; one in flight, never on the owner loop."""
        if self.gaming_busy:
            return
        self.gaming_busy = True
        _ = self.gaming_worker.submit(self.collect_gaming, epoch)

    def collect_gaming(self, epoch: int) -> None:
        """One bounded best-effort scan, never on the controller owner loop."""
        try:
            started = time.monotonic()
            if not self.gaming_enabled:
                result = ScanResult("CLEAR", started, reason="disabled")
            else:
                try:
                    result = self.gaming_scan()
                except Exception:
                    # Do not log exception bytes from process-controlled input.
                    result = ScanResult("UNKNOWN", started, reason="scanner_failed")
            self.gaming_result = result
            self.gaming_sink(result, epoch)
        finally:
            self.gaming_busy = False

    def collect(self, sample: SampleId, deadline: float) -> None:
        at = time.monotonic()
        inventory, sysfs, ac_online, discharge_rate_w = power.read_sysfs(Path("/sys"), at)
        upower_future = self.monitor.backend.query()
        thermal_future = self.queries.submit(self.temperature)
        try:
            on_battery = upower_future.result(timeout=max(0.001, deadline - time.monotonic()))
        except TimeoutError:
            on_battery = None
        try:
            hot = thermal_future.result(timeout=max(0.001, deadline - time.monotonic()))
        except TimeoutError:
            hot = None
        now = time.monotonic()
        fresh = 0 <= now - at <= 10
        observation = Observation(sample, now, inventory.credible(now), on_battery if fresh else None,
                                  sysfs.credible(now), (), hot,
                                  ac_online if fresh else None, discharge_rate_w if fresh else None,
                                  self.cfg.power.maintenance_mode, self.gaming_blocked)
        self.enqueue(lambda: self.finish(observation))

    def close(self) -> None:
        self.worker.shutdown(wait=True, cancel_futures=True)
        self.gaming_worker.shutdown(wait=True, cancel_futures=True)
        self.queries.shutdown(wait=True, cancel_futures=True)


def _close_workers(jobs: Jobs, providers: Providers, threads: tuple[threading.Thread, ...]) -> None:
    """Bound teardown without trusting observation reads to return.

    Executor shutdown(wait=False) still joins running threads at interpreter
    exit. A stuck read therefore needs a process-exit fallback, not just a
    nonblocking shutdown call. The owner has already revoked launch authority
    and the caller has attempted the independent miner stop. On failure leave
    protected cleanup to the namespace watchdog, which fences the workload and rechecks
    termination after this process and any in-flight Jobs are gone.
    """
    closed, failed = threading.Event(), threading.Event()

    def close() -> None:
        try:
            jobs.close()
            providers.close()
            for thread in threads:
                if thread.ident is not None:
                    thread.join()
        except BaseException:
            failed.set()
        finally:
            closed.set()

    threading.Thread(target=close, name="controller-teardown", daemon=True).start()
    if not closed.wait(SHUTDOWN_WORKER_GRACE_SECONDS) or failed.is_set():
        LOGGER.error("controller worker shutdown incomplete; deferring cleanup to supervisor")
        os._exit(1)


def run(cfg: config.Config, directory: Path, control: int, backend: NamespaceMiner,
        *, stop_event: threading.Event | None = None) -> int:
    """Run the foreground controller on the main thread."""
    if not os.getuid() or not os.geteuid():
        raise OSError("the controller requires an unprivileged account")
    safety: Queue[Callable[[], None]] = Queue()
    messages: Queue[Callable[[], None]] = Queue()
    stop = threading.Event() if stop_event is None else stop_event
    bound = threading.Event()
    providers = Providers(cfg, messages.put)
    jobs = Jobs(cfg, messages.put, backend=backend)
    policies = cfg.external.policies if cfg.external.enabled else ()
    external = PollWorkers(policies, messages.put) if policies else None
    state = BlockerState(directory / "state.json",
                         min_dwell_seconds=cfg.controller.min_dwell_seconds)
    owner = Controller(state, Ports(providers, jobs, time.monotonic),
                       gaming_enabled=cfg.gaming.enabled, external_policies=policies,
                       poll_external=external.request if external is not None else None,
                       external_clock=lambda: time.clock_gettime(time.CLOCK_BOOTTIME) if policies else time.monotonic())
    if external is not None:
        external.finish = owner.external_result
    providers.finish, jobs.finish = owner.observe, owner.complete
    jobs.authorize = lambda operation: operation == owner.operation and owner.authorize()
    providers.gaming_sink = (lambda result, epoch: safety.put(
        partial(owner.gaming_sample, result, Generation(epoch))))
    failures: list[str] = []

    def handle(request: ipc.Request, peer: ipc.Peer) -> ipc.Document:
        deadline = time.monotonic() + 0.75
        done = threading.Event()
        result: list[ipc.Document] = []
        def deliver() -> None:
            if time.monotonic() < deadline:
                result.append(owner.handle(request, peer))
            done.set()
        messages.put(deliver)
        return result[0] if done.wait(0.75) and result else {"ok": False, "error": "owner unavailable"}

    def serve() -> None:
        try:
            ipc.serve(control, handle, stop, bound=bound)
        except ipc.IPCError as error:
            LOGGER.error("control socket failed: %s", error)
            failures.append(str(error))
            stop.set()

    def emit(sample: power.PowerSample) -> None:
        safety.put(lambda: owner.safety("battery", power.blocked(sample, maintenance_mode=cfg.power.maintenance_mode)))

    def temperatures() -> None:
        prior: bool | None = None
        while not stop.is_set():
            hot = providers.temperature()
            if hot != prior:
                safety.put(partial(owner.safety, "thermal", hot))
                prior = hot
            messages.put(owner.refresh)
            _ = stop.wait(5)

    def gaming() -> None:
        while not stop.is_set():
            providers.request_gaming(int(owner.generation))
            _ = stop.wait(GAMING_POLL_SECONDS)

    def terminate(_number: int, _frame: FrameType | None) -> None:
        stop.set()

    threads = (threading.Thread(target=serve, daemon=True),
               threading.Thread(target=providers.monitor.run, args=(stop, emit), daemon=True),
               threading.Thread(target=temperatures, daemon=True),
               threading.Thread(target=gaming, daemon=True))
    old_term = signal.signal(signal.SIGTERM, terminate)
    old_int = signal.signal(signal.SIGINT, terminate)
    try:
        threads[0].start()
        if not bound.wait(2):
            raise OSError("IPC failed to bind")
        threads[1].start()
        threads[2].start()
        threads[3].start()
        owner.start()
        while not stop.is_set() and not owner.stopping:
            while not safety.empty():
                safety.get_nowait()()
            with suppress(Empty):
                messages.get(timeout=0.05)()
            owner.tick()
            if not backend.heartbeat():
                LOGGER.error("Miner supervisor lease lost")
                return 1
        return 1 if failures else 0
    finally:
        stop.set()
        try:
            try:
                owner.shutdown()
            finally:
                if external is not None:
                    external.close()
                try:
                    backend.stop(5)
                finally:
                    _close_workers(jobs, providers, threads)
                    backend.stop(5)
        finally:
            _ = signal.signal(signal.SIGTERM, old_term)
            _ = signal.signal(signal.SIGINT, old_int)
