# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Serialized bounded miner jobs; controller policy stays on its owner thread."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from subprocess import TimeoutExpired
from threading import Event
from typing import assert_never, final

from .config import Config
from .controller_io import Action, Completion, Job, Operation
from .rootless_miner import NamespaceMiner


@final
class Jobs:
    def __init__(self, cfg: Config, enqueue: Callable[[Callable[[], None]], None],
                 *, backend: NamespaceMiner,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg, self.enqueue = cfg, enqueue
        self.backend = backend
        self.clock = clock
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="miner-job")
        self.epoch = 0
        self.vacant_epoch: int | None = None
        self.operation: Operation | None = None
        self.finish: Callable[[Completion], None] = lambda _: None
        self.authorize: Callable[[Operation], bool] = lambda _: False
        # C4 stop-proof instrumentation; the proof is dated separately from cleanup.
        self.stop_requested_at: float | None = None
        self.empty_proof_received_at: float | None = None
        self.cleanup_finished_at: float | None = None
    def cancel(self) -> None:
        self.epoch += 1
        self.operation = None
        self.backend.revoke()

    def published(self) -> Operation | None:
        return self.operation

    def submit(self, job: Job) -> None:
        _ = self.worker.submit(self.perform, job, self.epoch)

    def ask(self, callback: Callable[[], bool], deadline: float) -> bool:
        ready = Event()
        result: list[bool] = []
        expires = min(deadline, self.clock() + 0.5)

        def deliver() -> None:
            if self.clock() < expires:
                result.append(callback())
            ready.set()
        self.enqueue(deliver)
        return ready.wait(max(0.0, expires - self.clock())) and result == [True] and self.clock() < expires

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
                    self.vacant_epoch = None
                    self.operation = None
                    self.stop_requested_at = self.clock()
                    self.backend.stop(3)
                    vacant = self.backend.empty()
                    if vacant is True:
                        proof_at = self.empty_proof_received_at = self.clock()
                        cleanup_at = self.cleanup_finished_at = self.clock()
                    success = vacant is True
                    if success:
                        self.vacant_epoch = epoch
                case Action.START:
                    def current() -> bool:
                        return not self._superseded(job, epoch) and self.clock() < job.deadline

                    if self.vacant_epoch != epoch or not current():
                        return
                    self.vacant_epoch = None
                    self.backend.publish(self.cfg, job.operation)

                    def authorized() -> bool:
                        return current() and self.authorize(job.operation)

                    def published() -> bool:
                        if not current():
                            return False
                        self.operation = job.operation
                        return authorized()

                    if not self.ask(published, job.deadline):
                        return
                    if not current():
                        return
                    success = (self.backend.start(job.operation, job.deadline,
                                                  lambda: self.ask(authorized, job.deadline))
                               and current())
                case _:
                    assert_never(job.action)
        except (OSError, RuntimeError, ValueError, TimeoutExpired):
            success = False
        finally:
            if job.action is Action.START and not success:
                self.operation = None
            completion = Completion(job, success, vacant, proof_at, cleanup_at)
            self.enqueue(lambda: self.finish(completion))

    def close(self) -> None:
        self.cancel()
        self.worker.shutdown(wait=True, cancel_futures=True)
