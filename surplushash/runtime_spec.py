# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Fixed protected operation consumer; only the xmrig identity may exec a miner."""

from __future__ import annotations

import json
import os
import pwd
import stat
from contextlib import ExitStack
from pathlib import Path
from typing import Final

from . import config
from .deployment import ENV, LOAD_JSON, DeploymentError, Tree
from .deployment import binary as binary
from .layout import Layout
from .paths import SYSTEM_PATHS, DeploymentPaths
from .xmrig_config import IsolatedRunner
from .xmrig_ledger import integer, keys, mapping, text

DIRECTORY: Final = str(SYSTEM_PATHS.miner_run_dir)
SPEC: Final = str(SYSTEM_PATHS.operation_spec)
FALLBACK: Final = str(SYSTEM_PATHS.miner_runtime_config)
BENCHMARK: Final = str(SYSTEM_PATHS.benchmark_config)


def publish(cfg: config.Config, generation: int, mode: str, *,
            tree: Tree | None = None, layout: Layout | None = None,
            runner: IsolatedRunner | None = None, paths: DeploymentPaths = SYSTEM_PATHS) -> None:
    if mode not in {"mine", "benchmark"}:
        raise DeploymentError("operation", "unsupported mode")
    gid = pwd.getpwnam("xmrig").pw_gid
    directory = paths.miner_run_dir
    anchor = Tree(layout=layout) if tree is None else tree
    with ExitStack() as stack:
        parent = anchor.pin(stack, str(directory.parent))
        created = True
        try:
            os.mkdir(directory.name, 0o700, dir_fd=parent)
        except FileExistsError:
            created = False
        fd = anchor.pin(stack, str(directory))
        if created:
            os.fchown(fd, anchor.uid, gid)
            os.fchmod(fd, 0o750)
        info = os.fstat(fd)
        if info.st_uid != anchor.uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o750:
            raise DeploymentError("operation", "incorrect protected operation directory")
        os.fsync(fd)
        os.fsync(parent)
    target = paths.miner_runtime_config if mode == "mine" else paths.benchmark_config
    executable = binary(cfg.xmrig.binary, layout=layout)
    if mode == "benchmark":
        from .xmrig_config import read_token, render_config

        document = render_config(cfg, read_token(paths.miner_config), executable,
                                 runner=runner, layout=layout)
        document["pools"] = []
        document["http"] = {"enabled": False}
        anchor.write(str(paths.benchmark_config), ((json.dumps(document) + "\n").encode(), 0o640, gid))
    document = {"generation": generation, "mode": mode, "binary": str(executable), "config": str(target)}
    anchor.write(str(paths.operation_spec), ((json.dumps(document) + "\n").encode(), 0o640, gid))


def protected(name: str, gid: int, *, tree: Tree | None = None,
               layout: Layout | None = None, paths: DeploymentPaths = SYSTEM_PATHS) -> bytes:
    anchor = Tree(layout=layout) if tree is None else tree
    with ExitStack() as stack:
        parent = anchor.pin(stack, str(Path(name).parent))
        info = os.stat(Path(name).name, dir_fd=parent, follow_symlinks=False)
        if info.st_uid != 0 or info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o640 or not stat.S_ISREG(info.st_mode):
            raise DeploymentError("operation", "incorrect protected file ownership/mode")
        if Path(name) == paths.operation_spec:
            directory = os.fstat(parent)
            if directory.st_gid != gid or stat.S_IMODE(directory.st_mode) != 0o750:
                raise DeploymentError("operation", "incorrect protected operation directory")
    data = anchor.read(name)
    if data is None:
        raise DeploymentError("operation", "missing protected file")
    return data


def miner(*, layout: Layout | None = None, paths: DeploymentPaths = SYSTEM_PATHS) -> int:
    try:
        account = pwd.getpwnam("xmrig")
        if os.geteuid() == 0 or os.geteuid() != account.pw_uid:
            raise DeploymentError("identity", "miner execution requires the unprivileged xmrig identity")
        document = mapping(LOAD_JSON(protected(str(paths.operation_spec), account.pw_gid, layout=layout, paths=paths)))
        keys(document, "generation mode binary config")
        _ = integer(document["generation"])
        mode = text(document["mode"])
        if mode not in {"mine", "benchmark"}:
            raise DeploymentError("operation", "unrecognized mode")
        cfg_data = Tree(layout=layout).read(str(paths.config_file))
        if cfg_data is None:
            raise DeploymentError("config", "missing public configuration")
        cfg = config.load(paths.config_file, miner_binary=paths.miner_binary)
        executable = binary(text(document["binary"]), layout=layout)
        if str(executable) != cfg.xmrig.binary:
            raise DeploymentError("operation", "binary differs from the protected configuration")
        target = str(paths.benchmark_config if mode == "benchmark" else paths.miner_runtime_config)
        if document["config"] != target:
            raise DeploymentError("operation", "caller-selected config is forbidden")
        _ = protected(target, account.pw_gid, layout=layout, paths=paths)
        credentials = os.environ.get("CREDENTIALS_DIRECTORY")
        if credentials and mode == "mine":
            if credentials != "/run/credentials/surplushash-xmrig.service":
                raise DeploymentError("credential", "unexpected credential directory")
            credential = Path(credentials) / "xmrig.json"
            if not os.statvfs(credential).f_flag & os.ST_RDONLY:
                raise DeploymentError("credential", "credentials must be on a read-only systemd mount")
            target = str(credential)
        argv = (str(executable), "--config", target, *(("--bench=1M",) if mode == "benchmark" else ()))
        os.execve(executable, argv, ENV)
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(f"surplushash: miner: {error}")
        return 1
