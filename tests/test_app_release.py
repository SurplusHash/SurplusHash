"""Real detached application signatures, isolated from user and XMRig trust."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from surplushash.__main__ import main
from surplushash.app_release import AppReleaseError, verify_archive


@pytest.fixture(autouse=True)
def fixture_gpg_path(monkeypatch: pytest.MonkeyPatch) -> None:
    from surplushash import app_release

    executable = shutil.which("gpg")
    if executable and not shutil.which("gpg", path=app_release.FIXED_PATH):
        monkeypatch.setattr(app_release, "FIXED_PATH", str(Path(executable).parent))


def test_rootless_offline_version(capsys) -> None:
    with patch("socket.socket", side_effect=AssertionError("no network")), patch("os.getuid", side_effect=AssertionError("no UID check")), pytest.raises(SystemExit) as ended:
        main(["--version"])
    assert ended.value.code == 0
    from surplushash import __version__

    assert capsys.readouterr().out == f"SurplusHash {__version__} (commit unknown)\n"


def test_production_trust_is_not_test_trust(tmp_path: Path) -> None:
    with pytest.raises(AppReleaseError, match="owner confirmation"):
        verify_archive(tmp_path / "missing", tmp_path / "missing.asc", key=b"", fingerprint="")


@pytest.fixture(scope="module")
def signing_key(tmp_path_factory):
    if shutil.which("gpg") is None:
        pytest.skip("GPG required")
    home = tmp_path_factory.mktemp("app-test-key")
    home.chmod(0o700)

    def gpg(*args: str) -> bytes:
        return subprocess.check_output(
            ["gpg", "--no-options", "--homedir", str(home), "--batch", "--yes",
             "--pinentry-mode", "loopback", "--passphrase", "", *args],
            env={**os.environ, "GNUPGHOME": str(home)}, stderr=subprocess.PIPE, timeout=30,
        )

    gpg("--quick-generate-key", "Application test only <app@example.invalid>", "ed25519", "cert", "0")
    pin = next(row.split(":")[9] for row in gpg("--with-colons", "--list-keys").decode().splitlines()
               if row.startswith("fpr:"))
    gpg("--quick-add-key", pin, "ed25519", "sign", "0")
    try:
        yield gpg, pin, gpg("--armor", "--export", pin), home
    finally:
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], check=True, timeout=10)


def test_detached_signature_tampering_and_wrong_pin(signing_key, tmp_path: Path) -> None:
    gpg, pin, key, _ = signing_key
    archive = tmp_path / "renamed.tar.gz"
    signature = tmp_path / "renamed.tar.gz.asc"
    archive.write_bytes(b"complete archive bytes")
    gpg("--armor", "--local-user", pin, "--output", str(signature), "--detach-sign", str(archive))
    verify_archive(archive, signature, key=key, fingerprint=pin)
    with pytest.raises(AppReleaseError):
        verify_archive(archive, signature)  # Production trust must reject fixture signatures.
    with pytest.raises(AppReleaseError, match="pinned primary"):
        verify_archive(archive, signature, key=key, fingerprint="A" * 40)
    archive.write_bytes(b"tampered archive bytes")
    with pytest.raises(AppReleaseError):
        verify_archive(archive, signature, key=key, fingerprint=pin)
    assert archive.read_bytes() == b"tampered archive bytes"
    assert signature.is_file(), "verification must not delete user inputs"


def test_real_signed_offline_staging(signing_key, tmp_path: Path) -> None:
    from surplushash import app_release
    from tests.test_app_archive import make_archive

    gpg, pin, key, _ = signing_key
    archive = tmp_path / "renamed.tar.gz"
    signature = Path(str(archive) + ".asc")
    make_archive(archive)
    gpg("--armor", "--local-user", pin, "--output", str(signature), "--detach-sign", str(archive))
    stage = tmp_path / "private"
    stage.mkdir(mode=0o700)
    verifier = app_release.verify_archive
    with patch.object(app_release, "verify_archive", side_effect=lambda a, s: verifier(a, s, key=key, fingerprint=pin)):
        source, version, commit = app_release.stage_release(stage, local=archive)
    assert source == stage / "source" and version == "0.6.0" and commit == "a" * 40
    assert archive.is_file() and signature.is_file()


@pytest.mark.parametrize("selection", ["tag", "commit"])
def test_clean_builder_stamps_and_verifies(signing_key, tmp_path: Path, monkeypatch, selection: str) -> None:
    import tarfile

    from qa import build_release as builder
    from surplushash import __version__

    _, pin, key, home = signing_key
    root = tmp_path / "repository"
    (root / "surplushash").mkdir(parents=True)
    (root / "qa").mkdir()
    (root / "surplushash/__init__.py").write_text(f'__version__ = "{__version__}"\n')
    (root / "surplushash/_build.py").write_text('COMMIT = "unknown"\n')
    (root / "pyproject.toml").write_text('''[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
[project]
name = "surplushash"
dynamic = ["version"]
dependencies = []
[tool.hatch.version]
path = "surplushash/__init__.py"
''')
    for args in (("init",), ("add", "."),
                 ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if selection == "tag":
        subprocess.run(["git", "-C", str(root), "tag", f"v{__version__}"], check=True)
    output = tmp_path / "artifacts"
    monkeypatch.setattr(builder, "ROOT", root)
    # Isolated test installation trust, not a production CLI bypass or key
    # exported by the builder. Production calls the bundled default verifier.
    monkeypatch.setattr(builder, "APP_GPG_FINGERPRINT", pin)
    monkeypatch.setattr(builder, "verify_archive", lambda a, s: verify_archive(a, s, key=key, fingerprint=pin))
    def empty_bundle(root, destination):
        import zipfile
        with zipfile.ZipFile(destination, "w"):
            pass
    monkeypatch.setattr(builder, "build_runtime_zip", empty_bundle)
    monkeypatch.setenv("GNUPGHOME", str(home))
    monkeypatch.setattr("sys.argv", ["build_release.py", "--" + selection,
                                      f"v{__version__}" if selection == "tag" else commit, "--sign", pin,
                                      "--non-interactive", "--output", str(output)])
    assert builder.main() == 0
    if selection == "commit":
        assert not subprocess.check_output(["git", "-C", str(root), "tag", "--list"], text=True).strip()
    archive = output / f"surplushash-{__version__}-bundle-v2.tar.gz"
    verify_archive(archive, Path(str(archive) + ".asc"), key=key, fingerprint=pin)
    with tarfile.open(archive) as source:
        stream = source.extractfile("surplushash/_build.py")
        assert stream is not None and commit.encode() in stream.read()
    import zipfile

    with zipfile.ZipFile(next(output.glob("*.whl"))) as wheel:
        assert commit.encode() in wheel.read("surplushash/_build.py")
        metadata = wheel.read(f"surplushash-{__version__}.dist-info/METADATA")
        assert f"Version: {__version__}".encode() in metadata
        assert b"Requires-Dist:" not in metadata
    # The builder refuses overwrites and dirty source rather than mislabelling.
    with pytest.raises(SystemExit):
        builder.main()
    (root / "surplushash/__init__.py").write_text("# dirty\n")
    with pytest.raises(SystemExit):
        builder.main()


@pytest.mark.parametrize("selector,signer", [("main", None), ("a" * 40, "B" * 40)])
def test_builder_refuses_moving_ref_or_unpinned_signer(monkeypatch, selector, signer) -> None:
    from qa import build_release as builder

    monkeypatch.setattr("sys.argv", ["build_release.py", "--commit", selector, "--sign",
                                      signer or builder.APP_GPG_FINGERPRINT])
    with patch.object(builder, "git", side_effect=AssertionError("refuse before Git/build/sign")), pytest.raises(SystemExit) as ended:
        builder.main()
    assert ended.value.code == 2


@pytest.mark.skipif(shutil.which("gpg") is None, reason="GPG required")
def test_bundled_production_certificate_matches_independently_confirmed_primary(tmp_path: Path) -> None:
    from surplushash.app_release import APP_GPG_FINGERPRINT, APP_PUBLIC_KEY, run_gpg

    assert APP_GPG_FINGERPRINT == "2DBF825EC43D38B2801C7B18FB3345B77357F610"
    home = tmp_path / "public-keyring"
    home.mkdir(mode=0o700)
    certificate = home / "public.asc"
    certificate.write_bytes(APP_PUBLIC_KEY)
    run_gpg(home, ("--import", str(certificate)), "import")
    listing = run_gpg(home, ("--with-colons", "--with-subkey-fingerprint", "--list-keys"), "fingerprint")
    assert len([line for line in listing.splitlines() if line.startswith("pub:")]) == 1
    assert f"fpr:::::::::{APP_GPG_FINGERPRINT}:" in listing


def test_builder_prepare_and_sign_separately(signing_key, tmp_path: Path, monkeypatch) -> None:
    import io
    import tarfile
    import zipfile

    from qa import build_release as builder
    from tests.test_app_archive import make_archive

    _, pin, key, home = signing_key
    commit = "a" * 40
    fixture = tmp_path / "fixture.tar.gz"
    make_archive(fixture)
    with tarfile.open(fixture) as source:
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as target:
            for member in source:
                target.addfile(member, source.extractfile(member))
    monkeypatch.setattr(builder, "git", lambda *args: (
        commit if args[0] == "rev-parse" else
        '__version__ = "0.6.0"\n' if args[0] == "show" else ""))
    monkeypatch.setattr(builder, "APP_GPG_FINGERPRINT", pin)
    monkeypatch.setattr(builder, "verify_archive", lambda a, s: verify_archive(a, s, key=key, fingerprint=pin))
    check_output = subprocess.check_output
    monkeypatch.setattr(builder.subprocess, "check_output", lambda command, **kwargs: (
        raw.getvalue() if command[0] == "git" else check_output(command, **kwargs)))
    run = subprocess.run
    builds = []

    def run_build(command, **kwargs):
        if command[0] == "uv":
            builds.append(command)
            return subprocess.CompletedProcess(command, 0)
        return run(command, **kwargs)

    monkeypatch.setattr(builder.subprocess, "run", run_build)

    bundles = []

    def bundle(root, destination):
        bundles.append(destination)
        with zipfile.ZipFile(destination, "w"):
            pass

    monkeypatch.setattr(builder, "build_runtime_zip", bundle)
    output = tmp_path / "output"
    base = ["build_release.py", "--commit", commit, "--output", str(output)]
    empty_home = tmp_path / "empty-keyring"
    empty_home.mkdir(mode=0o700)
    monkeypatch.setenv("GNUPGHOME", str(empty_home))
    monkeypatch.setattr("sys.argv", [*base, "--prepare-only"])
    assert builder.main() == 0
    assert len(builds) == 1
    archive = output / "surplushash-0.6.0-bundle-v2.tar.gz"
    signature = Path(str(archive) + ".asc")
    assert archive.is_file() and not signature.exists()
    monkeypatch.setenv("GNUPGHOME", str(home))
    monkeypatch.setattr("sys.argv", [*base, "--sign-only", "--sign", pin, "--non-interactive"])
    assert builder.main() == 0
    assert len(builds) == len(bundles) == 1
    verify_archive(archive, signature, key=key, fingerprint=pin)
    with pytest.raises(SystemExit):
        builder.main()
    signature.unlink()
    archive.write_bytes(b"not a bundle")
    with pytest.raises(SystemExit):
        builder.main()
    make_archive(archive, version="0.3.2")
    with pytest.raises(SystemExit):
        builder.main()
    archive.unlink()
    with pytest.raises(SystemExit):
        builder.main()
    assert len(builds) == len(bundles) == 1
    monkeypatch.setattr("sys.argv", [*base, "--prepare-only", "--sign-only"])
    with pytest.raises(SystemExit) as ended:
        builder.main()
    assert ended.value.code == 2
