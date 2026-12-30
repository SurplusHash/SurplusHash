# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Blocking miner operations used by the serialized runtime worker."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .config import Config
from .controller_io import Operation


@dataclass(frozen=True, slots=True)
class BackendCapabilities:
    """Supported backend mechanisms, independent of host probes or policy."""

    hugepage_leases: bool


class OperationResources(Protocol):
    """Optional deployment resources managed serially by the miner worker."""

    def reserve(self) -> None:
        """Reserve resources after preflight authorization."""
        ...

    def release(self) -> bool:
        """Release after stop and termination proof. Return false if proof is lost."""
        ...


class MinerBackend(Protocol):
    """Owns activation and termination of the entire managed workload.

    Jobs serializes publication, start, and normal stop. During shutdown an
    independent stop can overlap a job, and observers may query empty at any
    time. Implementations must handle these calls without requiring the owner
    loop to answer during shutdown.
    """

    @property
    def capabilities(self) -> BackendCapabilities: ...

    def publish(self, cfg: Config, operation: Operation) -> None:
        """Stage inputs for one operation without granting any launch authority.

        Runs on the worker. Any helper it invokes must have a finite timeout.
        Jobs rejects publication that finishes after the start deadline.
        """
        ...

    def start(self, operation: Operation, deadline: float, authorize: Callable[[], bool]) -> bool:
        """Request this published operation within an absolute monotonic deadline.

        Consult authorize at the activation boundary and enforce the deadline
        even if authorization was previously granted. A supervisor that can
        activate asynchronously or restart must also consult current authority
        at its own final gate. A timeout or ambiguous result requires stop and
        fresh termination proof before another activation attempt.
        """
        ...

    def stop(self, timeout: float) -> None:
        """Within timeout seconds, cancel pending activation and automatic restart.

        Success fences in-flight starts and leaves termination to be checked
        separately. Raise if the cancellation cannot be established within the
        budget. A later start requires a fresh proof and current authorization.
        """
        ...

    def empty(self) -> bool:
        """Bounded query for proof that the entire workload has terminated.

        Return False on uncertainty. Only a fresh proof after a successful stop
        permits cleanup or a new operation. A concurrent observer's proof is
        a snapshot and cannot itself authorize a subsequent launch.
        """
        ...
