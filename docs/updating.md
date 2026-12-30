# Application updates (experimental)

The dependency-aware v0.4 bundle requires a fresh installation: uninstall an
older release using its supported procedure, retaining configuration by default,
then install the authenticated new bundle. There is no legacy migration. Later
compatible releases update the application and its `runtime-deps.zip` together;
no Python package download is needed on the installed system.

Updates never
update XMRig, rewrite configuration/credentials/manual pause, or change boot
startup preferences. A running controller returns to active; a stopped controller
remains stopped. Mining re-evaluates current blockers rather than resuming blindly.

```sh
surplushash --version
surplushash update --check
sudo surplushash update
sudo surplushash update --from ./release.tar.gz
sudo surplushash update --recover
```

Check/from/recover are mutually exclusive. Check is rootless and read-only; an
available update still exits zero. Mutation requires root (exit 2 otherwise).
Network, authentication and update failures exit 1, including when the previous
application was automatically restored successfully. No downgrade, force,
unsigned-input or post-success rollback option exists.

Copy both `release.tar.gz` and `release.tar.gz.asc` for fully offline updates.
Renaming requires renaming both. Originals are never deleted. Online discovery
includes numeric GitHub pre-releases and requires the `bundle-v2.tar.gz`/signature pair;
availability does not authenticate an archive. Both update paths use the same
staged detached-GPG verification before extraction or candidate execution.

The project-owned Ed25519 application primary fingerprint is
**`2DBF825EC43D38B2801C7B18FB3345B77357F610`**. Its public certificate is bundled in
the installed application, independently of XMRig. GitHub Actions signs releases
using the `RELEASE_GPG_PRIVATE_KEY` environment secret, without a physical device
or the original owner's personal key. A candidate key, test fixture or signed Git tag
alone does not establish archive trust. Missing/incorrect trust still fails closed.

## Failure and interruption

Ordinary incomplete-publication/activation failures restore the protected previous
app, launcher, both units and app receipts automatically. An interrupted process
retains `/var/lib/surplushash/update.json` and its matching lifecycle hold. Any
journal, including a corrupt one or one without a hold, inhibits mining across
restart while status IPC remains available. Do not delete journals or holds.

Run `sudo surplushash update --recover`. With a broken/missing installed CLI, use
the known-good protected source copy printed before publication:

```sh
sudo /usr/bin/python3 -I -S -B /opt/surplushash/.update-backup/src/surplushash/__main__.py update --recover
```

Recovery restores an incomplete installation, or finishes finalisation of an
already committed outcome. Without a pending journal it does not restore an old
version. A retained backup is recovery material, not a version selector. If empty
proof, integrity or restoration cannot be established, inhibition/evidence remain
and the concrete failure is reported; there is no force-clear option. Preserve
foreign contents and ask the maintainer rather than removing safety records.

SurplusHash 0.5.0 retains the signed bundle-v2 format used by 0.4.x. Existing
0.4.x system-mode installations can use the normal signed update procedure above; the
application and its bundled runtime dependencies are updated together.

For rootless deployments, use the [manual signed update and rollback procedure](rootless.md).
