"""Exercise release publication without contacting GitHub."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "qa/publish_release.sh"


@pytest.mark.parametrize("mode,success", [("delayed", True), ("wrong_digest", False), ("extra", False)])
def test_publication_uses_creation_id_and_checks_inventory(tmp_path: Path, mode: str, success: bool) -> None:
    output = tmp_path / "artifacts"
    output.mkdir()
    archive = "surplushash-0.4.1-bundle-v2.tar.gz"
    for name in (archive, archive + ".asc", "release-notes.md"):
        (output / name).write_text(name)
    assets = [{"name": name, "state": "uploaded", "digest": "sha256:" + hashlib.sha256((output / name).read_bytes()).hexdigest()} for name in (archive, archive + ".asc")]
    (tmp_path / "assets.json").write_text(json.dumps(assets))
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\n" + '''
import json, os, pathlib, sys
root = pathlib.Path(os.environ["TEST_ROOT"])
args = sys.argv[1:]
with (root / "calls").open("a") as f: f.write(json.dumps(args) + "\\n")
if "POST" in args and "repos/owner/repo/releases" in args:
    payload = json.load(sys.stdin)
    assert payload["draft"] and payload["tag_name"] == "v0.4.1"
    print(json.dumps({"id": 123, "draft": True}))
elif "POST" in args:
    assert "/releases/123/assets?name=" in " ".join(args)
    print("{}")
elif "PATCH" in args:
    (root / "published").touch()
    print("{}")
else:
    assert args == ["api", "repos/owner/repo/releases/123"]
    count_file = root / "count"
    count = int(count_file.read_text()) + 1 if count_file.exists() else 1
    count_file.write_text(str(count))
    if os.environ["MODE"] == "delayed" and count == 1:
        sys.exit(1)
    assets = json.loads((root / "assets.json").read_text())
    if os.environ["MODE"] == "delayed" and count == 2: assets[0]["digest"] = None
    if os.environ["MODE"] == "wrong_digest": assets[0]["digest"] = "sha256:wrong"
    if os.environ["MODE"] == "extra": assets.append({"name": "extra", "state": "uploaded", "digest": "sha256:x"})
    print(json.dumps({"id": 123, "tag_name": "v0.4.1", "draft": not (root / "published").exists(), "prerelease": True, "assets": assets, "html_url": "https://example.test/release"}))
''')
    gh.chmod(0o755)
    git = tmp_path / "git"
    git.write_text('#!/bin/sh\nif [ "$1" = rev-parse ]; then echo tagobject; else printf "tagobject\\trefs/tags/v0.4.1\\ncommit\\trefs/tags/v0.4.1^{}\\n"; fi\n')
    git.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "TEST_ROOT": str(tmp_path), "MODE": mode, "OUTPUT": str(output), "TAG": "v0.4.1", "VERSION": "0.4.1", "GH_REPO": "owner/repo", "GITHUB_SHA": "commit"}
    result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True, check=False)
    assert (result.returncode == 0) == success, result.stderr
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    assert sum("POST" in call for call in calls) == 3
    assert sum("PATCH" in call for call in calls) == int(success)
    assert all("--paginate" not in call for call in calls)
    if success:
        assert int((tmp_path / "count").read_text()) == 4
