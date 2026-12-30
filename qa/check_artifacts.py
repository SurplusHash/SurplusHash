"""Read-only wheel/sdist licence, source and dependency checks (stdlib only)."""

import argparse
import email
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path


def check(directory: Path, *, source: Path | None = None, version: str | None = None) -> None:
    wheel, = directory.glob("*.whl")
    sdist, = (path for path in directory.glob("*.tar.gz")
              if not path.name.endswith(("-source.tar.gz", "-bundle-v2.tar.gz")))
    source = Path(__file__).resolve().parents[1] if source is None else source
    with zipfile.ZipFile(wheel) as archive:
        metadata = email.message_from_bytes(archive.read(next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))))
        if version is not None:
            assert metadata.get_all("Version") == [version], "wheel version mismatch"
        requirements = metadata.get_all("Requires-Dist", [])
        assert len(requirements) == 1 and re.fullmatch(r"urllib3[<>=,0-9. ]+", requirements[0]), requirements
        assert archive.read("surplushash/THIRD_PARTY_NOTICES.md") == (source / "THIRD_PARTY_NOTICES.md").read_bytes()
        licence = next(n for n in archive.namelist() if n.endswith("/licenses/LICENSE"))
        assert archive.read(licence) == (source / "LICENSE").read_bytes()
        for path in (source / "surplushash").glob("*.py"):
            assert archive.read("surplushash/" + path.name) == path.read_bytes(), path.name
    with tarfile.open(sdist) as archive:
        if version is not None:
            package_info = archive.extractfile(f"surplushash-{version}/PKG-INFO")
            assert package_info is not None, "missing sdist metadata"
            metadata = email.message_from_bytes(package_info.read())
            assert metadata.get_all("Version") == [version], "sdist version mismatch"
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            member = next(n for n in archive.getnames() if n.endswith("/" + name))
            assert archive.extractfile(member).read() == (source / name).read_bytes()
    print("Artifacts passed: source, GPL/attribution, urllib3 as the only runtime dependency")


def check_bundle(directory: Path, commit: str) -> None:
    from surplushash import __version__
    from surplushash.app_release import extract_archive

    archive = directory / f"surplushash-{__version__}-bundle-v2.tar.gz"
    with tempfile.TemporaryDirectory(prefix="surplushash-bundle-check-") as work:
        source = Path(work) / "source"
        if extract_archive(archive, source) != (__version__, commit):
            raise ValueError("Bundle version or commit disagrees with release source")
        check(directory, source=source, version=__version__)
        cli = source / "surplushash/__main__.py"
        empty_path = Path(work) / "empty-path"
        empty_path.mkdir()
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(cli), "rootless", "--help"],
            cwd=work, env={"PATH": str(empty_path), "PYTHONPATH": work},
            stdout=subprocess.PIPE, text=True, check=True, timeout=15,
        )
        if "{run,status,pause,resume}" not in result.stdout:
            raise ValueError("Bundled CLI did not expose rootless commands")
        print("Bundle passed: isolated rootless CLI smoke")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--bundle-commit", help="check the bundle built from this full source SHA")
    args = parser.parse_args()
    if args.bundle_commit:
        check_bundle(args.directory, args.bundle_commit)
    else:
        check(args.directory)
