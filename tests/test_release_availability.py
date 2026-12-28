"""Check that release publication refuses existing tags and drafts."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(("releases", "tag", "message"), [
    ('[[{"tag_name":"v0.4.0","draft":true}]]', "", "release or draft already uses"),
    ('[[]]', "deadbeef refs/tags/v0.4.0", "upstream tag v0.4.0 already exists"),
    ('[[]]', "", None),
])
def test_release_availability(tmp_path: Path, releases: str, tag: str, message: str | None) -> None:
    for name in ("gh", "git"):
        command = tmp_path / name
        command.write_text("#!/bin/sh\nprintf '%s\\n' \"$" + name.upper() + "_RESULT\"\n")
        command.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "qa/check_release_available.sh"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GH_RESULT": releases,
           "GIT_RESULT": tag, "GH_REPO": "SurplusHash/SurplusHash", "TAG": "v0.4.0"}
    result = subprocess.run(["bash", str(script)], env=env, text=True, capture_output=True, check=False)
    assert (result.returncode == 0) == (message is None)
    if message:
        assert message in result.stderr
