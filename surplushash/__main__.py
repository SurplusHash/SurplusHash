# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""SurplusHash command-line entry point."""

import os
import sys
from collections.abc import Sequence

# Isolated execution of the signed bundle does not put its source directory on
# sys.path. Add only the bundle's own source and bundled production dependencies.
if __package__ in (None, ""):
    _SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _SOURCE_ROOT not in sys.path:
        sys.path.insert(0, _SOURCE_ROOT)
    sys.path.append(os.path.join(_SOURCE_ROOT, "surplushash", "runtime-deps.zip"))


def main(argv: Sequence[str] | None = None) -> int:
    from surplushash.rootless_runtime import main as run

    return run(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
