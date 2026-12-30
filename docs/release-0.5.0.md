# SurplusHash v0.5.0 release notes

**Experimental.** This release adds rootless, foreground Linux deployment
without systemd. The dedicated user must be able to create user and PID
namespaces. The maintainer runs the acceptance test on the target Linux host
before approving the release.

Follow the [signed rootless deployment guide](rootless.md) for offline
installation, capability checks, lifecycle acceptance, configuration
and operation. Runtime Python dependencies are bundled and XMRig is
provisioned separately. The existing system-mode [signed update](updating.md)
continues to use the same bundle-v2 archive and project signing key.

## Maintainer acceptance and release

1. On a build machine with `uv`, use an independently trusted, clean checkout
   of the reviewed candidate commit. Build the production-layout bundle
   without signing or creating a tag.

   ```sh
   OUTPUT=$(mktemp -d)
   python3 qa/build_release.py --commit "$(git rev-parse HEAD)" --prepare-only --output "$OUTPUT"
   python3 -I -S -B - "$OUTPUT" <<'PY'
   import sys
   from pathlib import Path

   sys.path.insert(0, str(Path.cwd()))
   from surplushash.app_release import extract_archive

   output = Path(sys.argv[1])
   print(extract_archive(output / "surplushash-0.5.0-bundle-v2.tar.gz", output / "candidate"))
   PY
   ```

2. Transfer the resulting `candidate` tree through an authenticated channel to
   the target Linux host and set `CHECK` to that physical path. Run the
   [acceptance test](rootless.md#acceptance-test) with `sudo -u surplushash`. Keep the
   rehearsal separate from the signed installation and production state.
3. After CI and host acceptance pass, merge the release PR. Confirm that
   `main` is at the approved commit and declares `0.5.0`. Dispatch the existing
   workflow with GitHub CLI.

   ```sh
   gh workflow run release.yml --repo SurplusHash/SurplusHash --ref main
   ```

The workflow takes the version from the dispatched commit and reruns CI.
The existing release environment and pinned signing identity are required.
Before pushing the signed tag and publishing the prerelease, the workflow
verifies the detached signature, stages the authenticated bundle, and runs its
rootless CLI with isolated Python imports and no systemd tools on PATH.
See the [existing signing setup](release-0.4.0.md) for environment details.
