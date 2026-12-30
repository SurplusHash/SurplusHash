"""Bounded offline archive staging and extraction."""
from __future__ import annotations

import io
import tarfile
from pathlib import Path
from unittest.mock import patch

import pytest

from surplushash import app_release as release


def make_archive(path: Path, extras: list[tarfile.TarInfo] | None = None, *, version: str = "0.6.0") -> None:

    files = {"surplushash/__init__.py": f'__version__ = "{version}"\n'.encode(),
             "surplushash/_build.py": f'COMMIT = "{"a" * 40}"\n'.encode(),
             "surplushash/runtime-deps.zip": b"PK\x05\x06" + bytes(18),
             "surplushash/__main__.py": b'raise AssertionError("never execute candidate")\n',
             "surplushash/rootless_supervisor.py": b"fixture"}
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extras or []:
            archive.addfile(info, io.BytesIO(b"x" * info.size) if info.isfile() else None)


@pytest.mark.parametrize("name,kind", [("../outside", "file"), ("/outside", "file"), ("foo/../../outside", "file"),
                                      ("surplushash/__init__.py", "file"), ("link", "symlink"),
                                      ("hard", "hardlink"), ("fifo", "fifo"), ("sparse", "sparse")])
def test_unsafe_extraction_refuses(tmp_path: Path, name: str, kind: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = {"file": tarfile.REGTYPE, "symlink": tarfile.SYMTYPE,
                 "hardlink": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE, "sparse": tarfile.GNUTYPE_SPARSE}[kind]
    info.linkname = "outside"
    archive = tmp_path / "input.tar.gz"
    make_archive(archive, [info])
    with pytest.raises(release.AppReleaseError):
        release.extract_archive(archive, tmp_path / "source")
    assert not (tmp_path / "outside").exists()


def test_valid_extraction_checks_identity_and_modes(tmp_path: Path) -> None:
    archive = tmp_path / "input.tar.gz"
    make_archive(archive)
    source = tmp_path / "source"
    assert release.extract_archive(archive, source) == ("0.6.0", "a" * 40)
    assert (source / "surplushash/__main__.py").stat().st_mode & 0o777 == 0o644
    assert source.stat().st_mode & 0o777 == 0o700


def test_snapshot_refuses_links_fifo_and_bound(tmp_path: Path) -> None:
    import os

    original = tmp_path / "input"
    original.write_bytes(b"original")
    link = tmp_path / "link"
    link.symlink_to(original)
    with pytest.raises(OSError):
        release.snapshot(link, tmp_path / "copy", 100)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for path, limit in ((fifo, 100), (original, 1)):
        with pytest.raises(release.AppReleaseError):
            release.snapshot(path, tmp_path / "copy", limit)
    assert original.read_bytes() == b"original"


def test_untrusted_release_never_extracts_or_deletes_originals(tmp_path: Path) -> None:
    archive = tmp_path / "original.tar.gz"
    archive.write_bytes(b"untrusted")
    signature = Path(str(archive) + ".asc")
    signature.write_bytes(b"bad signature")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    with patch.object(release, "extract_archive", side_effect=AssertionError("not before trust")), pytest.raises(release.AppReleaseError):
        release.stage_release(stage, local=archive)
    assert archive.read_bytes() == b"untrusted" and signature.read_bytes() == b"bad signature"


@pytest.mark.parametrize("name", ["install.sh", "systemd/surplushash.service"])
def test_rootless_bundle_rejects_privileged_payload(tmp_path: Path, name: str) -> None:
    archive = tmp_path / "input.tar.gz"
    make_archive(archive, [tarfile.TarInfo(name)])
    with pytest.raises(release.AppReleaseError, match="Legacy privileged bundle"):
        release.extract_archive(archive, tmp_path / "source")
