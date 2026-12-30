# SPDX-License-Identifier: GPL-3.0-or-later
"""The public CLI exposes only the unprivileged controller commands."""

from unittest.mock import patch

import pytest

from surplushash.__main__ import main


def test_entry_point_forwards_arguments() -> None:
    with patch("surplushash.rootless_runtime.main", return_value=7) as run:
        assert main(["--directory", "/private", "status"]) == 7
    run.assert_called_once_with(["--directory", "/private", "status"])


@pytest.mark.parametrize("command", ["rootless", "install", "start", "uninstall", "__controller__"])
def test_removed_commands_are_rejected(command: str) -> None:
    with pytest.raises(SystemExit) as result:
        main(["--directory", "/private", command])
    assert result.value.code == 2


def test_help_shows_rootless_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        main(["--help"])
    assert result.value.code == 0
    assert "{run,status,pause,resume}" in capsys.readouterr().out
