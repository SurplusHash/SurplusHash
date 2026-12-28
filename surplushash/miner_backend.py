# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Blocking miner operations used by the serialized runtime worker."""

from dataclasses import dataclass
from typing import Protocol

from .config import Config
from .controller_io import Operation


@dataclass(frozen=True, slots=True)
class BackendCapabilities:
    """Supported backend mechanisms, independent of host probes or policy."""

    hugepage_leases: bool


class MinerBackend(Protocol):
    @property
    def capabilities(self) -> BackendCapabilities: ...

    def publish(self, cfg: Config, operation: Operation) -> None:
        """Publish the protected inputs against which a start is authorized."""
        ...

    def start(self) -> bool:
        """Request activation through the backend's final authorization gate."""
        ...

    def stop(self, timeout: float) -> None:
        """Cancel activation and request termination within the given timeout."""
        ...

    def empty(self) -> bool:
        """Prove the entire miner workload has exited; uncertainty cannot prove it."""
        ...
