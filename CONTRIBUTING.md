# Contributing to SurplusHash

Thank you for considering a contribution. SurplusHash is licensed under the
GNU General Public License v3.0 (GPLv3). By contributing, you agree to license
your work under the same license.

## Development setup

SurplusHash requires Python 3.11 or newer. urllib3 is the sole runtime
dependency and is used by the optional external policy provider. Hypothesis
is used only for development tests.

For development, we recommend [uv](https://docs.astral.sh/uv/):

```bash
uv sync --locked
.venv/bin/python -m pytest tests/ -q
```

## Running checks

Unit tests:

```bash
.venv/bin/python -m pytest tests/ -q
```

README inventory checker:

```bash
.venv/bin/python qa/check_readme.py
```

Type checking (required; CI runs mypy):

```bash
.venv/bin/mypy surplushash
```

Build the wheel and source distribution (also required in CI):

```bash
uv build
```

## Architecture invariants

Any change must preserve these safety properties. If your change relaxes one of
them, it must be discussed explicitly in the issue or pull request.

- **Fail-closed.** Unknown or stale safety state must inhibit mining.
- **Controller authority.** Every miner start must be freshly authorized by the
  running controller.
- **Unprivileged miner.** XMRig must never run as root.
- **Controller loss stops mining.** `BindsTo=` and cleanup paths must keep this
  true.
- **No MSR/kernel/firewall changes in v0.2.**
- **Localhost-only XMRig API.**
- **Receipt-authoritative install/uninstall.** Files, units, and identities are
  removed only if the install ledger records them as created by SurplusHash.

## Code conventions

- Python 3.11+ syntax, type hints, and `from __future__ import annotations`.
- Prefer dataclasses and frozen value objects for configuration and state.
- Use explicit test seams (protocols, injected functions) for anything that
  touches the filesystem, subprocesses, or network.
- No shell=True subprocess calls.
- No type-error suppression (`as any`, `@ts-ignore`, etc.).
- No untrusted PATH resolution in privileged code; use `FIXED_PATH`.
- File operations that run as root must use descriptor-relative paths
  (`dir_fd`, `O_NOFOLLOW`) where possible.

## Testing

- Add or update unit tests for any code change.
- Destructive integration tests belong in `qa/` and must run only in a
  disposable VM. Do not add destructive host mutation to the unit-test suite.
- A frozen release candidate requires `qa/qa_release_smoke.sh` in an explicitly
  approved disposable systemd VM, with `--yes` and a verified source SHA-256.
  See `qa/README.md`; the fixture never hashes or connects to a pool. Unit tests
  exercise its refusal and digest contracts, not VM success.
- If you add a new CLI command or config key, update the README and run
  `qa/check_readme.py`.

### VM lab workflow

The VM lab (`docs/development/vm-testing.md` when available) provides
disposable-VM acceptance procedures for cross-distribution testing. Unit tests
exercise algorithms only; real systemd/cgroup/SELinux and OS persistence require
VMs or boot media. Before submitting changes that affect installation,
lifecycle, gaming integration, or platform support, verify behavior in a
disposable VM matching the target distribution. See `docs/platforms.md` for the
support matrix and `qa/README.md` for destructive-suite invocation.

## Pull request workflow

1. Discuss architectural/security scope changes; ordinary fixes need no issue ceremony.
2. Create a short-lived feature branch (fork when needed), targeting `main`.
3. Keep commits atomic and write clear commit messages.
4. Ensure unit tests, the README checker, mypy, and the package build pass.
5. Update `CHANGELOG.md` under the unreleased section.
6. Submit a pull request describing what changed and why; squash merge only after CI passes.

## Experimental release preparation

The native bundle contains `surplushash/runtime-deps.zip`, generated outside the
source tree from the locked production wheels. uv exports the locked graph;
wheel hashes are checked before offline installation into the ZIP. Development
dependencies are excluded and third-party source is not committed. Only pure
Python ZIP-importable wheels are supported; marker-dependent graphs are currently
rejected. Update dependencies through the usual pyproject/uv.lock workflow and
build and sign a complete new bundle. Installed machines need no Python package
manager or dependency downloads.

`surplushash/__init__.py` is the sole version source; Hatch metadata derives from it.
The project-owned Ed25519 OpenPGP identity signs releases automatically in GitHub
Actions. The `release` environment stores its private key in the
`RELEASE_GPG_PRIVATE_KEY` secret. The public certificate and primary fingerprint
are pinned in `surplushash/app_release.py`; no physical device or original
owner's personal key is required. See [release preparation](docs/release-0.4.0.md)
for the workflow and publication steps.

For local recovery or development, an authorized key in an isolated GPG home
can build from a clean exact release tag:

```sh
python3 qa/build_release.py --tag v0.4.0 --sign 2DBF825EC43D38B2801C7B18FB3345B77357F610 --non-interactive
```

Before tag approval, `--commit FULL_SOURCE_SHA` selects the exact clean HEAD
without creating a tag. Set `GNUPGHOME` to an isolated keyring containing the
authorized key. The builder signs the complete bundle and verifies it against
the pinned application certificate; it rejects other primary fingerprints.
Use a new patch version instead of replacing published assets or tags.

Application acceptance uses `qa/update_acceptance.py` in the two approved
networkless disposable baselines, with isolated test-key source copies, the
non-hashing miner, a power-cycle between phases, and captured evidence. No test
trust/fault switch belongs in production code. Read
`docs/development/vm-testing.md` before any lifecycle test. No workstation rollout
or production signing is implied by passing tests.

## Questions?

Open a discussion issue. For security questions, see `SECURITY.md`.

SurplusHash is developed at https://github.com/SurplusHash/SurplusHash. The
`surplushash` package and CLI use `/etc/surplushash` and `/var/lib/surplushash`;
the systemd units are `surplushash.service` and `surplushash-xmrig.service`.
Before a fresh 0.4.0 installation, uninstall any previous SpareHash installation
using its original uninstall mechanism. Native artifacts are
`surplushash-0.4.0-bundle-v2.tar.gz` and its `.asc` signature.

Release automation and maintainer setup are documented in [the v0.4.0 release notes](docs/release-0.4.0.md).
