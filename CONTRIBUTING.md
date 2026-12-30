# Contributing to SurplusHash

Use Python 3.11–3.14 and the locked development dependencies.

```sh
uv sync --locked
.venv/bin/python -m pytest -q -ra
.venv/bin/ruff check surplushash qa tests
.venv/bin/python -m mypy surplushash
.venv/bin/python qa/check_readme.py
```

Run the [namespace capability probe and harmless lifecycle smoke test](docs/rootless.md#acceptance-test)
as the dedicated unprivileged account in a disposable environment. CI reports
when its kernel cannot execute the namespace tests. Keep signing keys,
credentials and target-specific details out of commits.

An exact clean commit can be built with
`python qa/build_release.py --commit "$(git rev-parse HEAD)" --prepare-only`.
Validate the outputs with
`python -m qa.check_artifacts dist --bundle-commit "$(git rev-parse HEAD)"`.
The maintainer dispatches the [release workflow](.github/workflows/release.yml)
after merging. It builds from that exact revision, validates the archives and
uses the existing signing key to sign the archive and Git tag before publishing.
