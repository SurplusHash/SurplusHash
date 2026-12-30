"""Check that the README documents the public CLI and valid example config."""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from surplushash.config import parse, validate  # noqa: E402
from surplushash.external_config import parse_external  # noqa: E402


def main() -> None:
    readme = (ROOT / "README.md").read_text()
    help_text = subprocess.check_output(
        [sys.executable, "-m", "surplushash", "--help"], cwd=ROOT, text=True,
    )
    actions = re.search(r"\{([a-z,]+)\}", help_text)
    assert actions is not None, "CLI help has no action list"
    documented = set(re.findall(r'^surplushash --directory "[^"]+" (\w+)$', readme, re.M))
    assert documented == set(actions[1].split(",")), "README commands disagree with CLI"
    example, = re.findall(r"```toml\n(.*?)```", readme, re.S)
    assert not validate(parse(example.encode()))
    policies = (ROOT / "docs/external-policies.md").read_text()
    for example in re.findall(r"```toml\n(.*?)```", policies, re.S):
        parse_external(tomllib.loads(example)["external"])
    for target in re.findall(r"\]\(([^):]+)\)", readme):
        assert (ROOT / target.split("#")[0]).is_file(), f"broken README link: {target}"
    print("README commands, configuration examples and links passed")


if __name__ == "__main__":
    main()
