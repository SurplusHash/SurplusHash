# Experimental rootless deployment on Linux

SurplusHash v0.5.0 can run in the foreground on Linux without systemd. Run
the capability probe and lifecycle smoke test on the target Linux host before
starting XMRig.

## Account, prerequisites and paths

Create a dedicated local user named `surplushash` using your distribution's
account management tools. Give it a nonzero UID and a dedicated primary group.
Keep it out of administrative groups and restrict access to the deployment
files it needs. From an authorized administrator's terminal, run every test
and controller action through `sudo -u surplushash`. Confirm with
`sudo -u surplushash id`.

You need Python 3.11 or newer with its Linux standard library, an XMRig ELF
binary built for the host CPU and installed loader, and system GnuPG for bundle
verification. The kernel must allow the dedicated account to create user and
PID namespaces, write its single UID/GID mappings, use `no_new_privs`,
parent-death signals, `CLOCK_BOOTTIME`, Unix sequenced-packet sockets and
`memfd_create` with file sealing. The watchdog needs the host's mounted
`/proc`, including `/proc/self/fd` and the boot ID. Use a local filesystem
with executable files, flock, hard links and directory fsync. Rootless mode
needs no cgroup delegation, kernel modifications, systemd services or runtime
privilege escalation. If the probe fails, leave mining disabled.

Use absolute physical paths. Change the example base path if needed for your
host. Resolve directory aliases with `cd -P` followed by `pwd -P`. Ensure
directories on the path are owned by root or the
dedicated UID and have no group/other write permission. Keep the path short
enough for Linux's Unix socket limit, including the `/state/ipc/control.sock`
suffix. The application and state trees should have no filesystem ACLs granting
access to unrelated accounts.

Set these variables in the administrator's shell. Use the actual absolute
path of the independently provisioned Python interpreter.

```sh
PYTHON=/usr/bin/python3
BASE=/srv/surplushash
APP="$BASE/apps/0.5.0"
STATE="$BASE/state"
SCRATCH="$BASE/smoke"
MINER="$BASE/bin/xmrig"
GROUP=$(id -gn surplushash)

# Provision a new private tree on the chosen volume.
sudo install -d -m 0700 -o surplushash -g "$GROUP" \
  "$BASE" "$BASE/apps" "$STATE" "$SCRATCH" "$BASE/bin"
sudo -u surplushash "$PYTHON" -I -S -B -V
```

Configuration lives at `$STATE/config.toml`. Keep it owned by
`surplushash` with mode 0600. The mode-0700 state directory also holds local
controller state, the lock, the watchdog marker and the IPC socket.

## Offline installation from a signed bundle

Obtain these two release assets on a trusted transfer machine and copy them
together to a location readable by `surplushash`.

- `surplushash-0.5.0-bundle-v2.tar.gz`
- `surplushash-0.5.0-bundle-v2.tar.gz.asc`

Obtain the staging script and its imports from an independently trusted,
reviewed SurplusHash checkout. Verify the commit through your established
project trust channel before using it. In particular, do not extract a
candidate bundle to obtain the verifier that will authenticate that bundle.
Confirm the pinned project primary fingerprint through that channel as well.
The pin is `2DBF825EC43D38B2801C7B18FB3345B77357F610`, distinct from XMRig's key.

```sh
TRUSTED=/absolute/path/to/trusted/SurplusHash
INBOX=/absolute/path/to/offline-assets
sudo -u surplushash "$PYTHON" -I -S -B "$TRUSTED/qa/stage_rootless.py" \
  --version 0.5.0 "$INBOX/surplushash-0.5.0-bundle-v2.tar.gz" "$APP"
sudo -u surplushash "$PYTHON" -I -S -B "$APP/surplushash/__main__.py" rootless --help
```

The staging script takes private bounded snapshots, verifies the detached
signature offline in a disposable GPG keyring against the embedded certificate
and primary pin, then uses the existing bounded bundle-v2 extractor. The
extractor rejects traversal, duplicate entries, links and special files. The
authenticated version must match the requested version. Existing application
directories are refused. Serialize manual staging and deployment changes.

The verifier uses trusted GPG in `/usr/sbin:/usr/bin:/sbin:/bin`. If the host
lacks it, run the staging command as an unprivileged user on a trusted Linux
staging machine, then transfer the **authenticated extracted tree** through an
authenticated channel to a new `$APP`. Keep the copied tree private and owned
by `surplushash`. Invoke the application by its absolute script path with
`-I -S -B` as shown. It loads its own modules and bundled dependency ZIP without
host site packages, `PYTHONPATH`, pip or network access for installation.

Separately verify an XMRig release for your architecture against the XMRig
project's signing key and signed checksums, or provision a binary through
your established trusted software channel. Copy that ELF as a regular
executable file to `$MINER` with mode 0755 or 0700, owned by root or
`surplushash`. Use a binary without set-ID bits or file capabilities. Run
only after passing the acceptance test below. No system installer is used.

## Acceptance test

From the same authorized administrator shell, set `CHECK` to the authenticated
application tree. For a pre-release rehearsal, use the extracted bundle
built from the independently trusted, reviewed candidate commit and
transfer it through a trusted channel. That bundle includes the locked
dependency ZIP needed when launching these commands with `-S`.

```sh
CHECK="$APP"
sudo -u surplushash "$PYTHON" -I -S -B "$CHECK/qa/rootless_probe.py" --check-pid-namespace
```

The probe must report `"pid_namespace_check": "available"`. The lifecycle
test needs a native C compiler or a copy of the exact fixture compiled
for the host CPU and libc on a trusted build machine. Set `CC` to the
compiler's absolute path. Compile and run under the dedicated account.

```sh
CC=/usr/bin/cc
sudo -u surplushash "$CC" -std=c11 -O2 -Wall -Wextra -Werror \
  -o "$SCRATCH/workload" "$CHECK/qa/fixtures/rootless_workload.c"
sudo -u surplushash "$PYTHON" -I -S -B "$CHECK/qa/rootless_lifecycle_smoke.py" \
  --scratch "$SCRATCH" --fixture "$SCRATCH/workload"
```

Use a freshly compiled fixture at that path. The smoke test uses a private
temporary state directory and a harmless ELF that opens no network sockets.
It checks namespace PID 1, nonzero UID, zero effective capabilities and the
sealed configuration descriptor. It verifies start revocation, instance
locking, removal of ordinary and separate-session descendants after normal
stop or controller/watchdog failure, and same-boot refusal plus prior-boot
marker recovery. Require every `PASS` line and exit status zero before
enabling the deployment.

## Example configuration for a headless server

Create this file as `surplushash` with mode 0600. Substitute your wallet, pool
and physical XMRig path. Enable the thermal guard only after checking the host
exposes appropriate readable sensors to the account.

```toml
version = 1
wallet = "REPLACE_WITH_YOUR_WALLET"

[pool]
host = "pool.example"
port = 443
tls = true

[cpu]
mode = "spare-capped"
max_threads_percent = 25

[gaming]
enabled = false

[hugepages]
enabled = false

[xmrig]
binary = "/srv/surplushash/bin/xmrig"
```

To gate mining on host load or availability, add `[external]` and
`[[external.policies]]` from the [Prometheus-compatible policy examples](external-policies.md).
Use reachable, trusted endpoints and a query that returns one fresh result.
Every enabled policy must permit mining. Denials, timeouts, missing values
and expired authorization inhibit mining.

## Operation

Run in the foreground. In a separate authorized administrator session,
set the same variables and issue status, pause or resume through the same
state directory.

```sh
sudo -u surplushash "$PYTHON" -I -S -B "$APP/surplushash/__main__.py" rootless --directory "$STATE" run
sudo -u surplushash "$PYTHON" -I -S -B "$APP/surplushash/__main__.py" rootless --directory "$STATE" status
sudo -u surplushash "$PYTHON" -I -S -B "$APP/surplushash/__main__.py" rootless --directory "$STATE" pause
sudo -u surplushash "$PYTHON" -I -S -B "$APP/surplushash/__main__.py" rootless --directory "$STATE" resume
```

Shut down with Ctrl-C in the foreground terminal or send SIGTERM to the
known controller PID as `surplushash`. Wait for the process to exit and check
that `$STATE/workload.pending` is absent before maintenance. Manual pause
persists across clean restarts. Automatic boot integration is optional.

The watchdog holds the instance lock and fences launches using a two-second
lease renewed by the controller loop. If the controller dies or stops renewing,
the watchdog kills PID 1 in the workload namespace and waits for teardown.
The watchdog never restarts the controller or miner. After a watchdog failure,
a current-boot pending marker blocks restart because cleanup is unproven.
Preserve the marker and reboot before retrying. A replacement controller
recognizes and clears the previous boot's marker. Review the error if it
reports an invalid marker.

The miner and controller use the same unprivileged account. The namespaces
provide process supervision. They do not form a filesystem or network
sandbox. The binary can access files and the network with the account's
permissions. XMRig runs at nice level 19 with its HTTP API, hugepages and MSR
access disabled.

## Manual update, rollback and uninstall

- **Update.** Verify and stage the desired signed bundle into a new versioned
  app directory using the offline procedure. Run its isolated CLI help and
  smoke test. Pause and cleanly stop the old controller. Confirm the marker
  is absent, then back up the private state directory and configuration to
  a private location. Point `APP` at the new version and start it with the
  same state directory. Review status before resuming.
- **Rollback.** Pause and cleanly stop the new controller. Verify the marker
  is absent, then point `APP` at the retained prior authenticated version.
  If that version needs the older state/configuration, retain a private
  copy of the newer state and restore the stopped backup with its owner and
  modes intact. Start and check status before resuming. Never restore state
  or switch versions to bypass a live lock or a pending marker.
- **Uninstall.** Pause and stop the controller and wait for clean teardown.
  Remove any restart job you added. Keep a private configuration backup if
  needed. Delete only the versioned app directories you staged and, for
  full removal, this deployment's private state and scratch directories.
  Remove the separately provisioned XMRig binary and account only if they
  are dedicated to this deployment. An unproven shutdown requires the
  recovery procedure above before removing state.
