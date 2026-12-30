# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors
"""Application archive trust, deliberately independent of XMRig trust."""
from __future__ import annotations

import ast
import gzip
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Final

# Project-owned SurplusHash release signing certificate.
# Public trust anchor for application releases.
# Independent of XMRig release verification.
APP_GPG_FINGERPRINT: Final = "2DBF825EC43D38B2801C7B18FB3345B77357F610"
APP_PUBLIC_KEY: Final = b"""-----BEGIN PGP PUBLIC KEY BLOCK-----

mDMEazJn9xYJKwYBBAHaRw8BAQdAeU6zz/0fEzjVThYXBD+gjhv97JAbczhP3Cfh
WDPkxC20G1N1cnBsdXNIYXNoIFJlbGVhc2UgU2lnbmluZ4iQBBMWCgA4FiEELb+C
XsQ9OLKAHHsY+zNFt3NX9hAFAmsyZ/cCGwMFCwkIBwIGFQoJCAsCBBYCAwECHgEC
F4AACgkQ+zNFt3NX9hCnGgEAsA/jxxLlfIrDsxqHZrbbAKC6siLH5WWvW5J4BblF
SP0A/jAZ1o0l9adTT04fOdKs+NrpmEisbHKOdF5W3fmvbTYI
=amyj
-----END PGP PUBLIC KEY BLOCK-----
"""
ARCHIVE_LIMIT: Final = 32 * 1024 * 1024
EXPANDED_LIMIT: Final = 128 * 1024 * 1024
SIGNATURE_LIMIT: Final = 2 * 1024 * 1024
FILE_LIMIT: Final = 4096


class AppReleaseError(Exception):
    """Release identity, authenticity or archive contract refusal."""


def version_tuple(version: str) -> tuple[int, int, int]:
    if len(version) > 60 or re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version) is None:
        raise AppReleaseError("Expected numeric MAJOR.MINOR.PATCH version")
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


def snapshot(source: Path, destination: Path, limit: int) -> None:
    """No-follow bounded snapshot of a regular local input; originals survive."""
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
            raise AppReleaseError("Local release input must be a nonempty bounded regular file")
        with destination.open("xb") as output:
            total = 0
            while chunk := stream.read(min(65536, limit - total + 1)):
                total += len(chunk)
                if total > limit:
                    raise AppReleaseError("Local release input exceeds size bound")
                output.write(chunk)
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise AppReleaseError("Local release input changed during snapshot")


def _literal(path: Path, name: str) -> str:
    """Parse identity as data, not imports from candidate code."""
    try:
        nodes = ast.parse(path.read_bytes()).body
        values = [ast.literal_eval(node.value) for node in nodes if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)]
    except (OSError, ValueError, SyntaxError, RecursionError) as error:
        raise AppReleaseError(f"Invalid candidate {name}") from error
    if len(values) != 1 or not isinstance(values[0], str):
        raise AppReleaseError(f"Missing or ambiguous candidate {name}")
    return values[0]


def extract_archive(archive: Path, destination: Path) -> tuple[str, str]:
    """Manually extract ordinary files only, after bounded gzip expansion."""
    destination.mkdir(mode=0o700)
    seen: set[str] = set()
    total = 0
    try:
        with tempfile.TemporaryFile() as raw:
            with gzip.open(archive, "rb") as compressed:
                while chunk := compressed.read(min(65536, EXPANDED_LIMIT - total + 1)):
                    total += len(chunk)
                    if total > EXPANDED_LIMIT:
                        raise AppReleaseError("Expanded archive exceeds size bound")
                    raw.write(chunk)
            raw.seek(0)
            with tarfile.open(fileobj=raw, mode="r:") as source:
                for count, member in enumerate(source, 1):
                    parts = member.name.rstrip("/").split("/")
                    name = "/".join(parts)
                    if (count > FILE_LIMIT or not name or name in seen or any(p in ("", ".", "..") for p in parts)
                            or "\\" in name or "\x00" in name
                            or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                            or member.sparse is not None
                            or member.size < 0 or member.size > EXPANDED_LIMIT):
                        raise AppReleaseError("Unsafe, duplicate or oversized archive member")
                    seen.add(name)
                    target = destination.joinpath(*parts)
                    if member.isdir():
                        target.mkdir(mode=0o755, parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                        stream = source.extractfile(member)
                        if stream is None:
                            raise AppReleaseError("Missing archive member contents")
                        with stream, target.open("xb") as output:
                            while chunk := stream.read(65536):
                                output.write(chunk)
                        target.chmod(0o644)
        required = ("surplushash/__main__.py", "surplushash/rootless_supervisor.py",
                    "surplushash/runtime-deps.zip")
        if not set(required) <= seen or any(not (destination / name).is_file() for name in required):
            raise AppReleaseError("Candidate is missing the foreground entry point, supervisor or dependencies")
        if "install.sh" in seen or any(name == "systemd" or name.startswith("systemd/") for name in seen):
            raise AppReleaseError("Legacy privileged bundle is unsupported")
        version = _literal(destination / "surplushash/__init__.py", "__version__")
        version_tuple(version)
        commit = _literal(destination / "surplushash/_build.py", "COMMIT")
        if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
            raise AppReleaseError("Candidate requires a full source commit stamp")
        return version, commit
    except (OSError, tarfile.TarError, EOFError) as error:
        raise AppReleaseError(f"Cannot safely extract source archive: {error}") from error


def stage_release(staging: Path, *, local: Path) -> tuple[Path, str, str]:
    """Verify local snapshots before extracting into a private staging tree."""
    info = staging.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise AppReleaseError("Release staging must be a private directory")
    archive, signature = staging / "release.tar.gz", staging / "release.tar.gz.asc"
    try:
        snapshot(local, archive, ARCHIVE_LIMIT)
        snapshot(Path(str(local) + ".asc"), signature, SIGNATURE_LIMIT)
        verify_archive(archive, signature)
        source = staging / "source"
        version, commit = extract_archive(archive, source)
        return source, version, commit
    except OSError as error:
        raise AppReleaseError(f"Cannot stage application release: {error}") from error


FIXED_PATH: Final = "/usr/sbin:/usr/bin:/sbin:/bin"


def run_gpg(home: Path, args: tuple[str, ...], stage: str) -> str:
    """No user config, user keyring, auto retrieval, shell or ambient PATH."""
    executable = shutil.which("gpg", path=FIXED_PATH)
    if executable is None:
        raise AppReleaseError("GnuPG is required for offline verification")
    try:
        result = subprocess.run(
            (executable, "--no-options", "--homedir", str(home), "--batch", "--no-tty", "--no-autostart",
             "--no-auto-key-retrieve", "--auto-key-locate", "clear", *args),
            env={"PATH": FIXED_PATH, "GNUPGHOME": str(home), "LC_ALL": "C"}, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AppReleaseError(f"{stage}: GPG unavailable or timed out: {exc}") from exc
    if result.returncode != 0:
        raise AppReleaseError(f"{stage}: GPG exited {result.returncode}")
    return result.stdout


def verify_archive(archive: Path, signature: Path, *, key: bytes = APP_PUBLIC_KEY,
                   fingerprint: str = APP_GPG_FINGERPRINT) -> None:
    """Authenticate disposable staged inputs; never delete caller originals.

    Explicit trust arguments are for the local release builder and isolated
    tests, not CLI/environment options on the installed updater.
    """
    if re.fullmatch(r"[0-9A-F]{40}", fingerprint) is None or not 0 < len(key) <= 2 * 1024 * 1024:
        raise AppReleaseError("Maintainer signing key is not configured; owner confirmation required")
    try:
        with tempfile.TemporaryDirectory(prefix="surplushash-app-gpg-") as directory:
            home = Path(directory)
            home.chmod(0o700)
            certificate = home / "key.asc"
            certificate.write_bytes(key)
            run_gpg(home, ("--import", str(certificate)), "import")
            listing = run_gpg(home, ("--with-colons", "--fingerprint", "--list-keys"), "fingerprint")
            primaries: list[str] = []
            primary = False
            for line in listing.splitlines():
                fields = line.split(":")
                if fields[0] in {"pub", "sub"}:
                    primary = fields[0] == "pub"
                elif fields[0] == "fpr" and primary:
                    primaries.append(fields[9])
                    primary = False
            if primaries != [fingerprint]:
                raise AppReleaseError("Application certificate does not match pinned primary signer")
            status = run_gpg(home, ("--status-fd", "1", "--verify", str(signature.absolute()),
                                    str(archive.absolute())), "signature")
            records = [line.removeprefix("[GNUPG:] ").split() for line in status.splitlines()
                       if line.startswith("[GNUPG:] ")]
            valid = [row for row in records if row and row[0] == "VALIDSIG"]
            bad = {"BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "NO_PUBKEY",
                   "NODATA", "FAILURE", "ERROR", "KEYEXPIRED", "SIGEXPIRED", "KEYREVOKED"}
            if (any(row and row[0] in bad for row in records) or len(valid) != 1
                    or len(valid[0]) != 11 or valid[0][10] != fingerprint
                    or len([row for row in records if row and row[0] == "GOODSIG"]) != 1):
                raise AppReleaseError("Archive signature does not authenticate the pinned application signer")
    except (OSError, IndexError) as error:
        raise AppReleaseError(f"Application signature verification failed: {error}") from error
