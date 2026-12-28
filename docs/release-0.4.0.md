# SurplusHash v0.4.0 release preparation

**Experimental/Beta; not yet tagged or published.** The dependency-aware
deployment implementation is prepared for release. No architecture changes are
included in this release preparation.

## Release highlights

- Prometheus-compatible external blockers can gate mining through multiple
  independently configured policies. Every policy must authorize; unknown,
  blocked, malformed, stale or failed observations inhibit mining. Each policy's
  authorization expires independently.
- The locked production Python dependency set is bundled in native release
  archives and signed application updates. Python imports are isolated from host
  site packages.
- Application updates authenticate the signed bundle before applying the
  application and its runtime dependency ZIP together.
- Runtime dependencies are limited to compatible pure Python wheels that can be
  imported directly from a ZIP. Native extensions and unsupported wheel layouts
  are rejected. Development dependencies such as Hypothesis are not shipped.
- A one-time fresh installation is required. There is no backward-compatible
  migration or in-place installer upgrade from earlier releases. Uninstall any previous SpareHash installation using its original uninstall
  mechanism, then install
  v0.4.0 fresh. Configuration is retained by default during removal.

## Validation and release boundary

The upstream baseline `cf3d85b013880d76d91c397ee142d6b006af4186` has passing
GitHub CI. Release preparation runs the repository's nonprivileged test,
lint, type-check, build and artifact checks, and verifies that the committed
runtime dependency bundle can be built from `pyproject.toml` and `uv.lock` using
real production wheels.

The new native deployment has **not** undergone fresh VM lifecycle validation.
No VM provisioning, privileged installation, uninstall, update or mining tests
are part of this release preparation. The v0.3 lifecycle evidence does not
validate the new native v0.4 dependency deployment.

## Application signing trust

The project-owned Ed25519 OpenPGP public certificate and primary fingerprint
`2DBF825EC43D38B2801C7B18FB3345B77357F610` are pinned in
`surplushash/app_release.py`. Verify them independently before a fresh
installation. No physical device or original owner's personal key is required.

## One-time GitHub setup

Create the `release` environment and restrict its deployment branch to `main`.
Set the environment secret `RELEASE_GPG_PRIVATE_KEY` to the ASCII-armored private
OpenPGP signing key. No GitHub variables are required. The signing key must be
usable non-interactively. Production credentials are managed by the maintainer.

## Routine release

Run **Actions → Release → Run workflow → main**, or:

```sh
gh workflow run release.yml --repo SurplusHash/SurplusHash --ref main
```

Monitor the run in Actions. The workflow builds the selected commit and invokes:

```sh
python3 qa/build_release.py --commit "$GITHUB_SHA" --sign "$FINGERPRINT" --non-interactive --output "$OUTPUT"
```

`FINGERPRINT` comes from the application's pinned configuration and `OUTPUT` is
a temporary directory. The workflow verifies the bundle and tag before pushing
the tag, creates a draft, checks the two asset digests, and publishes a prerelease.
Confirm the run, tag target and both assets on the release page.

If a tag or release exists, the workflow stops without overwriting it. If a failure
occurs after the tag push, inspect the tag signature, target, draft and uploaded
assets independently. The maintainer must resolve the partial publication manually;
do not rerun until the conflicting tag and release are deliberately resolved.
Never force-update a tag or overwrite a published asset. If publication has already
occurred, prepare a new version instead of replacing its artifacts.

## Recovering a partial publication

A failed run can leave a signed tag, a draft, or uploaded assets. Do not rerun
or overwrite anything. In Actions, record the run's source commit and release ID
(if printed); a creation request may succeed even if its response was lost. Inspect
releases, including drafts, and the remote tag for that version. Verify the signed
tag against the independently trusted project certificate and confirm its target
is the intended commit. Download any assets and independently verify the bundle's
detached signature, both SHA-256 digests, and the exact expected asset inventory.

If the release is already published, leave its tag and assets untouched and make a
new version for any correction. For an incomplete draft, a maintainer may finish it
manually only after independently establishing the provenance and integrity of both
expected artifacts; upload only missing assets and publish only after confirming
both uploaded digests and the exact inventory. Do not replace an existing asset.
If provenance or integrity cannot be established, leave the partial publication
unpublished and decide on a new version. Never force-update the tag. A missing draft
or lost creation response requires inspection before taking any action because the
server may have accepted the request.
