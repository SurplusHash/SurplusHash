# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Nonblocking controller ports; adapters own bounded external work, never policy."""

from __future__ import annotations

import logging
import selectors
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, NewType, Protocol, assert_never

from .ipc import Document, Peer, Request, Uid, Verb
from .power import Evidence, PowerSample, blocked
from .state import BlockerState, StatePersistenceError

Generation = NewType("Generation", int)
SampleId = NewType("SampleId", int)
SafetyBlocker = Literal["battery", "gaming", "thermal"]


class Action(StrEnum):
    START = "start"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class Operation:
    generation: Generation


@dataclass(frozen=True, slots=True)
class Observation:
    """One concurrent collection, including ALL configured live gaming users.

    None is unknown. Battery inventory False means confirmed desktop/UPS-only.
    Thermal False also represents a disabled or positively unavailable guard.
    Provider adapters must invalidate dead monitors and parse input at the edge.

    ``gaming_authoritative`` is the legacy priority-gaming boolean, not a claim
    of complete game coverage. The production controller independently checks
    its accepted best-effort scan's freshness; an aggregate cannot renew it.
    ``gaming`` remains the legacy per-user aggregate used only when no
    authoritative reducer has spoken.
    """

    sample: SampleId
    at: float
    battery_present: bool | None
    upower: bool | None
    sysfs: bool | None
    gaming: tuple[tuple[Uid, bool | None], ...]
    thermal: bool | None
    ac_online: bool | None = None
    discharge_rate_w: float | None = None
    maintenance_mode: bool = False
    gaming_authoritative: bool | None = None

    def blockers(self) -> tuple[tuple[str, bool], ...]:
        battery = blocked(PowerSample(self.at, Evidence(self.battery_present, self.at),
                                      Evidence(self.upower, self.at), Evidence(self.sysfs, self.at),
                                      self.ac_online, self.discharge_rate_w),
                          maintenance_mode=self.maintenance_mode)
        gaming = (self.gaming_authoritative if self.gaming_authoritative is not None
                  else any(value is not False for _, value in self.gaming))
        return (("battery", battery), ("gaming", gaming), ("thermal", self.thermal is not False))


@dataclass(frozen=True, slots=True)
class Job:
    action: Action
    operation: Operation
    deadline: float
    submitted_at: float = 0.0


@dataclass(frozen=True, slots=True)
class Completion:
    job: Job
    success: bool
    workload_empty: bool = False
    empty_proof_at: float | None = None
    cleanup_finished_at: float | None = None


class Providers(Protocol):
    def request(self, sample: SampleId, deadline: float) -> None:
        """Enqueue concurrent fresh queries; never wait; deadline yields unknown."""
        ...


class Jobs(Protocol):
    """One bounded serialized worker for the same managed miner workload.

    START publishes a protected operation and checks authorization before activation.
    STOP cancels activation and proves the entire workload empty. cancel revokes
    queued STARTs immediately; a dispatched start still meets the supervisor's
    final authorization gate. Workers enforce deadlines and deliver Completion on
    the selector owner thread.
    All methods here are enqueue/local-state operations, never helper waits.
    """

    def submit(self, job: Job) -> None: ...
    def cancel(self) -> None: ...
    def published(self) -> Operation | None:
        """Return locally tracked successfully published specification, no I/O."""
        ...


@dataclass(frozen=True, slots=True)
class Ports:
    providers: Providers
    jobs: Jobs
    clock: Callable[[], float]


class LoopOwner(Protocol):
    stopping: bool
    def tick(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Source:
    """Readable pipe/socket; drain bounded events without waiting or IPC framing."""

    fd: int
    dispatch: Callable[[], None]


def run_loop(owner: LoopOwner, sources: tuple[Source, ...]) -> None:
    """Owner-thread serialization: safety sources precede job/IPC completions.

    Pass sources in safety-first order. IPC transport must live off-loop because
    ipc.serve has bounded but blocking per-frame reads; marshal requests through
    a Source and return responses to its worker, never mutate state there.
    """
    with selectors.DefaultSelector() as selector:
        for source in sources:
            _ = selector.register(source.fd, selectors.EVENT_READ)
        while not owner.stopping:
            readable = {key.fd for key, _ in selector.select(0.05)}
            for source in sources:
                if source.fd in readable:
                    source.dispatch()
            owner.tick()


class CommandOwner(Protocol):
    running: bool
    observation: Observation | None
    ports: Ports
    state: BlockerState
    ready: bool
    generation: Generation
    def invalidate(self) -> None: ...
    def sync(self) -> None: ...
    def apply(self) -> None: ...
    def refresh(self) -> None: ...
    def shutdown(self) -> None: ...
    def gaming_status(self) -> Document: ...
    def external_status(self) -> Document: ...


def dispatch(owner: CommandOwner, request: Request, peer: Peer) -> Document:
    """Typed IPC routing only; every mutation goes through the controller owner."""
    try:
        match request.verb:
            case Verb.STATUS:
                external = owner.external_status()
                observation = owner.observation
                age = None if observation is None else owner.ports.clock() - observation.at
                return {"ok": True, "ready": owner.ready, "blockers": list(owner.state.active()),
                        "generation": owner.generation,
                        "running": owner.running,
                        "reasons": {name: value[0] for name, value in owner.state.active().items()},
                        "observation_age": age, "gaming_detection": owner.gaming_status(),
                        **({"external_policies": external} if external else {})}
            case Verb.PAUSE:
                if owner.state.set("manual", "manual pause", "ipc").changed:
                    owner.invalidate()
            case Verb.RESUME:
                if owner.state.resume().changed:
                    owner.invalidate()
            case _:
                assert_never(request.verb)
    except StatePersistenceError:
        logging.getLogger(__name__).error("manual persistence failed", exc_info=True)
        owner.shutdown()
        return {"ok": False}
    owner.apply()
    return {"ok": True}
