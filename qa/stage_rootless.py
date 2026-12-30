# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage a pinned, offline bundle from an already trusted SurplusHash checkout."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))

from surplushash.app_release import AppReleaseError, stage_release, version_tuple  # noqa: E402
from surplushash.rootless_miner import open_trusted  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="expected numeric release version")
    parser.add_argument("archive", type=Path, help="local bundle-v2 archive with adjacent .asc")
    parser.add_argument("destination", type=Path, help="new directory below a private application parent")
    args = parser.parse_args()
    if not os.getuid() or not os.geteuid():
        parser.error("stage the application as its unprivileged owner")
    destination = args.destination
    try:
        version_tuple(args.version)
        parent = destination.parent
        if not parent.is_absolute() or parent != parent.resolve(strict=True):
            raise AppReleaseError("Destination parent must be an absolute physical path")
        fd = open_trusted(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            info = os.fstat(fd)
        finally:
            os.close(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise AppReleaseError("Destination parent must be a private directory owned by this user")
        if os.path.lexists(destination):
            raise AppReleaseError("Destination already exists")
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=parent) as temporary:
            source, version, commit = stage_release(Path(temporary), local=args.archive)
            if version != args.version:
                raise AppReleaseError(f"Expected {args.version}, found authenticated version {version}")
            if os.path.lexists(destination):
                raise AppReleaseError("Destination already exists")
            source.rename(destination)
        print(f"Staged SurplusHash {version} ({commit}) at {destination}")
    except (AppReleaseError, OSError, ValueError) as error:
        parser.exit(1, f"surplushash: {error}\n")


if __name__ == "__main__":
    main()
