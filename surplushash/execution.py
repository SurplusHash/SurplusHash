# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Dependencies supplied by the deployment when assembling the controller."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import NoReturn, Protocol

from .config import Config
from .ipc import Handler
from .miner_backend import BackendCapabilities, MinerBackend, OperationResources
from .paths import DeploymentPaths


class RuntimeLifecycle(Protocol):
    def ready(self) -> None:
        """Notify the supervisor after IPC binds and the controller observes."""
        ...

    def worker_shutdown_failed(self) -> NoReturn:
        """Exit without joining workers under a supervisor that fences the workload.

        The supervisor must prevent pending activation, stop the workload, and
        independently prove termination before cleaning up or allowing activation.
        This may run with live workers, after authorization was revoked and an
        independent stop was attempted. It must not clean up inside this process.
        """
        ...


class ControlServer(Protocol):
    def __call__(self, path: Path, handler: Handler, stop: Event, /, *, bound: Event) -> None: ...


@dataclass(frozen=True, slots=True)
class ExecutionProfile:
    """Trusted assembly inputs. Runtime calls cleanup only after stop and proof."""

    paths: DeploymentPaths
    backend: MinerBackend
    lifecycle: RuntimeLifecycle
    expected_uid: int
    serve: ControlServer
    cleanup: Callable[[DeploymentPaths, MinerBackend], int]
    resources: Callable[[Config, DeploymentPaths, MinerBackend], OperationResources | None] | None = None
    keepalive: Callable[[], bool] | None = None
    revoke: Callable[[], None] | None = None

    @property
    def capabilities(self) -> BackendCapabilities:
        return self.backend.capabilities
