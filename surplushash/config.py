# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Typed TOML configuration for Surplushash."""

from __future__ import annotations

import os
import tempfile
import tomllib
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Final, TypedDict, TypeVar, cast

from surplushash.config_checks import valid_pool_host as _is_valid_pool_host
from surplushash.external_config import (
    POLICY_FIELDS,
    ExternalConfig,
    parse_external,
    validate_external,
)

T = TypeVar("T")


class ConfigError(ValueError):
    """A configuration file could not be parsed into the supported schema."""


class RawConfig(TypedDict, total=False):
    version: int
    wallet: str
    donate_level: int
    pool: dict[str, str | int | bool]
    cpu: dict[str, str | int]
    thermal: dict[str, bool | int]
    power: dict[str, bool]
    gaming: dict[str, bool | list[str] | str]
    controller: dict[str, int]
    xmrig: dict[str, str]
    external: dict[str, object]


def _field(data: RawConfig | dict[str, str | int | bool | list[str] | dict[str, str | int | float | bool]], key: str, default: T, expected: type[T]) -> T:
    value = data.get(key, default)
    if type(value) is not expected:
        raise ConfigError(f"{key} must be {expected.__name__}")
    return cast(T, value)


@dataclass(frozen=True, slots=True)
class Pool:
    host: str = ""
    port: int = 3333
    tls: bool = False
    worker: str = "surplushash"


@dataclass(frozen=True, slots=True)
class Cpu:
    mode: str = "spare"
    max_threads_percent: int = 75


@dataclass(frozen=True, slots=True)
class Thermal:
    enabled: bool = False
    pause_c: int = 85
    resume_c: int = 75


@dataclass(frozen=True, slots=True)
class Power:
    maintenance_mode: bool = False


@dataclass(frozen=True, slots=True)
class Gaming:
    """Best-effort Steam activity detection."""

    enabled: bool = True


@dataclass(frozen=True, slots=True)
class Controller:
    min_dwell_seconds: int = 60


@dataclass(frozen=True, slots=True)
class Xmrig:
    binary: str = "xmrig"


@dataclass(frozen=True, slots=True)
class Config:
    version: int = 1
    wallet: str = ""
    donate_level: int = 1
    pool: Pool = field(default_factory=Pool)
    cpu: Cpu = field(default_factory=Cpu)
    thermal: Thermal = field(default_factory=Thermal)
    power: Power = field(default_factory=Power)
    gaming: Gaming = field(default_factory=Gaming)
    controller: Controller = field(default_factory=Controller)
    xmrig: Xmrig = field(default_factory=Xmrig)
    external: ExternalConfig = field(default_factory=ExternalConfig)

    @classmethod
    def from_dict(cls, data: RawConfig) -> Config:
        return _construct(data)

    def to_dict(self) -> RawConfig:
        data = asdict(self)
        if self.external == ExternalConfig():
            del data["external"]
        else:
            data["external"]["policies"] = list(data["external"]["policies"])
        return cast(RawConfig, cast(object, data))


DEFAULTS: Final = Config()


def validate(cfg: Config) -> list[str]:
    """Return human-readable validation errors for a typed configuration."""
    errors: list[str] = []
    if cfg.version != 1:
        errors.append("version must be 1")
    if not 1 <= cfg.donate_level <= 99:
        errors.append("donate_level must be between 1 and 99")
    if not 1 <= cfg.pool.port <= 65535:
        errors.append("pool.port must be between 1 and 65535")
    if cfg.pool.host and not _is_valid_pool_host(cfg.pool.host):
        errors.append("pool.host must be a hostname or IPv4 address without scheme, port or path")
    if cfg.cpu.mode not in ("spare", "spare-capped"):
        errors.append("cpu.mode must be spare or spare-capped")
    if not 1 <= cfg.cpu.max_threads_percent <= 100:
        errors.append("cpu.max_threads_percent must be between 1 and 100")
    if cfg.thermal.resume_c >= cfg.thermal.pause_c:
        errors.append("thermal.resume_c must be lower than pause_c (hysteresis)")
    if cfg.controller.min_dwell_seconds < 0:
        errors.append("controller.min_dwell_seconds must be non-negative")
    try:
        validate_external(cfg.external)
    except ValueError as exc:
        errors.append(str(exc))
    return errors


def _table(data: RawConfig, name: str) -> dict[str, str | int | bool | list[str] | dict[str, str | int | float | bool]]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return cast(dict[str, str | int | bool | list[str] | dict[str, str | int | float | bool]], value)


def _unknown(data: dict[str, str | int | bool | list[str] | dict[str, str | int | float | bool]], allowed: tuple[str, ...], prefix: str) -> None:
    for key in data.keys() - allowed:
        raise ConfigError(f"unknown configuration key {prefix}{key}")


def _construct(data: RawConfig, *, miner_binary: Path = Path("xmrig")) -> Config:
    top = ("version", "wallet", "donate_level", "pool", "cpu", "thermal", "power", "gaming", "controller", "xmrig", "external")
    for key in data.keys() - set(top):
        raise ConfigError(f"unknown configuration key {key}")
    try:
        external = parse_external(data.get("external", {}))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    pool, cpu = _table(data, "pool"), _table(data, "cpu")
    thermal, gaming = _table(data, "thermal"), _table(data, "gaming")
    power = _table(data, "power")
    _unknown(power, ("maintenance_mode",), "power.")
    controller, xmrig = _table(data, "controller"), _table(data, "xmrig")
    sections = ((pool, ("host", "port", "tls", "worker"), "pool."), (cpu, ("mode", "max_threads_percent"), "cpu."), (thermal, ("enabled", "pause_c", "resume_c"), "thermal."), (gaming, ("enabled",), "gaming."), (controller, ("min_dwell_seconds",), "controller."), (xmrig, ("binary",), "xmrig."))
    for section, allowed, prefix in sections:
        _unknown(section, allowed, prefix)
    try:
        return Config(
            version=_field(data, "version", 1, int), wallet=_field(data, "wallet", "", str), donate_level=_field(data, "donate_level", 1, int),
            pool=Pool(host=_field(pool, "host", "", str), port=_field(pool, "port", 3333, int), tls=_field(pool, "tls", False, bool), worker=_field(pool, "worker", "surplushash", str)),
            cpu=Cpu(mode=_field(cpu, "mode", "spare", str), max_threads_percent=_field(cpu, "max_threads_percent", 75, int)),
            thermal=Thermal(enabled=_field(thermal, "enabled", False, bool), pause_c=_field(thermal, "pause_c", 85, int), resume_c=_field(thermal, "resume_c", 75, int)),
            power=Power(maintenance_mode=_field(power, "maintenance_mode", False, bool)),
            gaming=Gaming(enabled=_field(gaming, "enabled", True, bool)),
            controller=Controller(min_dwell_seconds=_field(controller, "min_dwell_seconds", 60, int)),
            xmrig=Xmrig(binary=_field(xmrig, "binary", str(miner_binary), str)),
            external=external,
        )
    except TypeError as exc:
        raise ConfigError(f"invalid configuration value: {exc}") from exc


def load(path: str | Path, *, miner_binary: Path = Path("xmrig")) -> Config:
    """Read TOML, apply partial-file defaults, and parse into Config."""
    return parse(Path(path).read_bytes(), miner_binary=miner_binary)


def parse(contents: bytes, *, miner_binary: Path = Path("xmrig")) -> Config:
    if len(contents) > 128 * 1024:
        raise ConfigError("config.toml exceeds 128 KiB")
    try:
        data = cast(RawConfig, tomllib.loads(contents.decode()))
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"malformed TOML: {exc}") from exc
    cfg = _construct(data, miner_binary=miner_binary)
    if errors := validate(cfg):
        raise ConfigError("; ".join(errors))
    return cfg


def _string(value: str) -> str:
    escaped: list[str] = []
    for character in value:
        codepoint = ord(character)
        if character == "\\":
            escaped.append("\\\\")
        elif character == '"':
            escaped.append('\\"')
        elif character in "\b\t\n\f\r":
            escaped.append({"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}[character])
        elif codepoint < 0x20 or codepoint == 0x7f:
            escaped.append(f"\\u{codepoint:04X}")
        else:
            escaped.append(character)
    return '"' + "".join(escaped) + '"'


def _value(value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _string(value)
    return repr(value)


def _serialize(cfg: Config) -> str:
    lines = [f"version = {cfg.version}", f"wallet = {_string(cfg.wallet)}", f"donate_level = {cfg.donate_level}"]
    sections: tuple[tuple[str, dict[str, str | int | float | bool | tuple[str, ...] | dict[str, str | int | float | bool]]], ...] = (
        ("pool", {"host": cfg.pool.host, "port": cfg.pool.port, "tls": cfg.pool.tls, "worker": cfg.pool.worker}),
        ("cpu", {"mode": cfg.cpu.mode, "max_threads_percent": cfg.cpu.max_threads_percent}),
        ("thermal", {"enabled": cfg.thermal.enabled, "pause_c": cfg.thermal.pause_c, "resume_c": cfg.thermal.resume_c}),
        ("power", {"maintenance_mode": cfg.power.maintenance_mode}),
        ("gaming", {"enabled": cfg.gaming.enabled}),
        ("controller", {"min_dwell_seconds": cfg.controller.min_dwell_seconds}),
        ("xmrig", {"binary": cfg.xmrig.binary}),
    )
    for title, fields in sections:
        lines.extend(("", f"[{title}]"))
        for key, value in fields.items():
            rendered = _value(cast(str | int | float | bool, value))
            lines.append(f"{key} = {rendered}")
    if cfg.external != ExternalConfig():
        lines.extend(("", "[external]", f"enabled = {_value(cfg.external.enabled)}"))
        for policy in cfg.external.policies:
            lines.extend(("", "[[external.policies]]"))
            for key in POLICY_FIELDS:
                lines.append(f"{key} = {_value(getattr(policy, key))}")
    return "\n".join(lines) + "\n"


def save(cfg: Config, path: str | Path, warn_overwrite: bool = True) -> None:
    """Atomically write the supported schema with restrictive predictable permissions."""
    errors = validate(cfg)
    if errors:
        raise ConfigError("; ".join(errors))
    serialized = _serialize(cfg)
    destination = Path(path)
    if warn_overwrite and destination.exists():
        warnings.warn(f"overwriting configuration {destination}", UserWarning, stacklevel=2)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent, delete=False) as temporary:
            temporary_name = temporary.name
            _ = temporary.write(serialized)
            temporary.flush()
            os.fchmod(temporary.fileno(), 0o600)
        os.replace(temporary_name, destination)
    except OSError as exc:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)
        raise ConfigError(f"cannot save config {destination}: {exc}") from exc
