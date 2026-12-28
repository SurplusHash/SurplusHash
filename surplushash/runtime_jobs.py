# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Serialized bounded miner jobs; controller policy stays on its owner thread."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event, Thread
from typing import assert_never, final

from .config import Config
from .controller_io import Action, Completion, Job, Mode, Operation
from .deployment import ENV
from .hugepages import LeaseManager
from .miner_backend import MinerBackend
from .sysdetect import Capabilities
from .systemd_miner import SYSTEMD_MINER

# The deployed updater, uninstaller and QA helpers share the systemd proof.
empty = SYSTEMD_MINER.empty


@final
class Jobs:
    def __init__(self, cfg: Config, enqueue: Callable[[Callable[[], None]], None],
                 *, backend: MinerBackend, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg, self.enqueue = cfg, enqueue
        self.backend = backend
        self.clock = clock
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="miner-job")
        self.epoch = 0
        self.operation: Operation | None = None
        self.watched: Operation | None = None
        self.finish: Callable[[Completion], None] = lambda _: None
        self.authorize: Callable[[], bool] = lambda: False
        self.pages = LeaseManager(empty_proof=backend.empty) if backend.capabilities.hugepage_leases else None
        self.numa = Capabilities.detect(environ=ENV).numa_nodes if self.pages is not None and cfg.hugepages.enabled else None
        self.finished: Callable[[Operation], None] = lambda _: None
        self.stop = Event()
        # C4 stop-proof instrumentation; the proof is dated separately from cleanup.
        self.stop_requested_at: float | None = None
        self.empty_proof_received_at: float | None = None
        self.cleanup_finished_at: float | None = None
        self.watcher = Thread(target=self.watch, daemon=True)
        self.watcher.start()

    def watch(self) -> None:
        while not self.stop.wait(0.25):
            operation = self.watched
            if operation is not None and operation.mode is Mode.BENCHMARK and self.backend.empty():
                self.enqueue(partial(self.finished, operation))

    def cancel(self) -> None:
        self.epoch += 1
        self.operation = None
        self.watched = None

    def published(self) -> Operation | None:
        return self.operation

    def submit(self, job: Job) -> None:
        _ = self.worker.submit(self.perform, job, self.epoch)

    def ask(self, callback: Callable[[], bool]) -> bool:
        ready = Event()
        result: list[bool] = []
        def deliver() -> None:
            result.append(callback())
            ready.set()
        self.enqueue(deliver)
        return ready.wait(0.5) and result == [True]

    def _superseded(self, job: Job, epoch: int) -> bool:
        """Reject a START whose submit predates a newer STOP or generation revocation."""
        return (epoch != self.epoch
                or (self.stop_requested_at is not None and self.stop_requested_at >= job.submitted_at))

    def perform(self, job: Job, epoch: int) -> None:
        success, vacant = False, False
        proof_at: float | None = None
        cleanup_at: float | None = None
        try:
            match job.action:
                case Action.STOP:
                    self.stop_requested_at = self.clock()
                    self.backend.stop(3)
                    vacant = self.backend.empty()
                    if vacant:
                        proof_at = self.empty_proof_received_at = self.clock()
                        if self.pages is not None:
                            _ = self.pages.cleanup()
                        cleanup_at = self.cleanup_finished_at = self.clock()
                    success = vacant
                case Action.START:
                    if self._superseded(job, epoch) or self.clock() >= job.deadline:
                        return
                    self.backend.publish(self.cfg, job.operation)
                    def published() -> bool:
                        if epoch != self.epoch:
                            return False
                        self.operation = job.operation
                        return self.authorize()
                    if not self.ask(published):
                        return
                    if self.pages is not None:
                        _ = self.pages.reserve_after_authorization(self.cfg.hugepages.enabled, self.numa,
                                                                  self.cfg.hugepages.pages, authorized=True)
                    if self._superseded(job, epoch):
                        return
                    success = self.backend.start()
                    self.watched = job.operation if success and epoch == self.epoch else None
                case _:
                    assert_never(job.action)
        except (OSError, RuntimeError, ValueError):
            success = False
        finally:
            completion = Completion(job, success, vacant, proof_at, cleanup_at)
            self.enqueue(lambda: self.finish(completion))

    def close(self) -> None:
        self.cancel()
        self.stop.set()
        self.watcher.join(timeout=2)
        self.worker.shutdown(wait=True, cancel_futures=True)
