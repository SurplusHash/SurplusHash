# SurplusHash Architecture

This document explains the design invariants and major components of SurplusHash.
It is intended for contributors and reviewers who need to understand the system
without access to the original planning conversations.

## Overview

SurplusHash is a fail-closed safety controller around an unprivileged XMRig
process. The controller (`surplushash.service`) runs as root, observes the host,
and decides whether mining is allowed. The miner (`surplushash-xmrig.service`)
runs as the dedicated `xmrig` user and is started only after a fresh
authorization from the controller.

```
┌──────────────────────┐     IPC      ┌──────────────────────┐
│  surplushash.service   │◄────────────►│ surplushash-xmrig.svc  │
│  (root controller)   │  authorize   │ (xmrig user miner)   │
└──────────────────────┘              └──────────────────────┘
         │
         │ observes
         ▼
   battery / gaming / thermal / manual blockers
```

## Core invariants

1. **Fail-closed.** Any unknown, stale, or unreadable safety observation is
   treated as a blocker. Mining starts only when the controller has a fresh,
   complete observation and every blocker is clear.

2. **Controller is the authority.** No process other than the controller can
   authorize a miner start. systemd's `ExecCondition` delegates this decision
   to the controller on every start attempt.

3. **Miner is unprivileged.** The `xmrig` user has no special capabilities.
   The binary is root-owned and read-only.

4. **Controller loss stops mining.** The miner unit `BindsTo=` the controller
   unit. A controller stop or crash propagates to the miner.

5. **Every start is freshly authorized.** Authorization is tied to a monotonic
   generation counter. A stale authorization from a previous generation cannot
   start a new miner process.

## Controller state machine

The controller is a single-threaded owner loop (`runtime.py`) with off-loop
workers for blocking observations (power, thermal, gaming) and serialized
systemd jobs (start/stop).

Key state:

- `generation`: incremented whenever a blocker changes or a reload occurs.
- `mode`: `mine` or `benchmark`.
- `observation`: the most recent concurrent sample of all blockers.
- `observed_generation`: the generation for which the current observation was
  taken.
- `launch_permitted`: set when a START job is submitted; consumed by
  authorization.
- `external`: the active durable update/uninstall lease, separate from generation.
- `excluded`: inhibits launches while a lifecycle operation holds the stack.
- `permanent_hold`: retains launch inhibition after uninstall commit.

### Lifecycle of a mining start

1. A fresh observation arrives with every blocker clear.
2. `apply()` decides mining is allowed and no job is pending.
3. A STOP job is submitted first if the previous miner state is not known to be
   empty.
4. Once empty, a START job is submitted; `launch_permitted` is set.
5. systemd starts the miner unit.
6. The `ExecCondition` (`__authorize_miner__`) calls the controller over IPC.
7. `authorize()` checks:
   - observation is fresh (<= 1 second old);
   - `observed_generation == generation`;
   - `launch_permitted` is true;
   - no blockers are active;
   - the published operation matches the controller's current operation.
8. If all checks pass, the condition returns success and systemd runs
   `__miner_exec__` as the `xmrig` user.
9. If any check fails, the condition returns failure and XMRig does not start.

### Why a generation counter?

A safety event can arrive while a START job is in flight. The generation counter
lets the controller distinguish an in-flight job that was authorized for an old
state from one that is still valid. When a blocker changes, the generation is
incremented, `launch_permitted` is revoked, and any late authorization request
is denied.

## Blockers

The blocker registry (`state.py`) is the single source of truth for whether
mining is allowed. There are four blockers:

| Blocker | Source | Fail-closed behavior |
|---|---|---|
| battery | UPower + `/sys/class/power_supply` | Unknown or stale state inhibits mining |
| gaming | Lutris-derived Steam reaper scan | Genuine scan failures/stale results inhibit; successful no-match may clear |
| thermal | CPU sensor (`coretemp`, `k10temp`, `zenpower`) | Default off; when enabled, missing/unreadable sensor inhibits mining |
| manual | `surplushash pause` / `surplushash resume` | Persists across controller restarts via state file |

Debug blockers (`surplushash debug set-blocker`) are synthetic and only add to
the real blockers. Clearing a debug blocker never clears a real blocker. This
prevents debug tooling from accidentally masking a real safety condition.

## Observed generation vs authorization

`observed_generation` records the generation for which the most recent
observation was collected. `authorize()` requires `observed_generation ==
generation`. This means:

- A blocker change invalidates the current observation.
- A reload invalidates the current observation.
- An authorization cannot be reused after any state change.

## Controller → miner lifecycle

The miner unit is `static`, not `enabled`. It is started only by the controller
through `systemctl start surplushash-xmrig.service`. The unit has:

```ini
BindsTo=surplushash.service
ExecCondition=+/usr/local/bin/surplushash __authorize_miner__
ExecStart=/usr/local/bin/surplushash __miner_exec__
User=xmrig
Group=xmrig
```

`BindsTo=` ensures the miner stops if the controller stops. The `+` prefix on
`ExecCondition=` runs the condition as root so it can open the control socket
(which is `root:surplushash 0660`). The actual miner process runs as `xmrig`.

## IPC trust and authorization

The control socket is a Unix domain socket at `/run/surplushash/ipc/control.sock`,
owned `root:surplushash` with mode `0660`. The server uses `SO_PEERCRED` to learn
the caller's UID/GID.

- Root-only verbs: `reload`, `debug-set`, `debug-clear`, `authorize-start`,
  `benchmark`, `begin-update`, `update-status`, `end-update`.
- Group-gated verbs: `status`, `pause`, `resume`, `gaming-start`, `gaming-end`.

Per-UID rate limiting prevents a local user from flooding the socket.

## Durable external lifecycle lease

`lifecycle_lease.py` stores one active record at
`/var/lib/surplushash/lifecycle-lease.json`: `request_id`, `purpose` (`update` or
`uninstall`), and a unique token unrelated to the controller generation.
`begin-update` persists the hold before acknowledgment. Replaying the same
active request ID and purpose returns the same token without invalidating state
again; a competing request is rejected as lifecycle busy. Corrupt or unreadable
records inhibit launches rather than being treated as absent.

On controller restart, the record restores launch inhibition. No empty-cgroup
proof survives restart: `update-status` reports ready only after a fresh STOP
completion proves the miner cgroup empty, with no pending job. Stale tokens are
rejected. An update commit durably removes the lease before releasing the hold,
invalidates authorization, and requests fresh observations. An abort can release
an uncommitted hold, but cannot lift committed retirement.

Public root uninstall is controller-independent, not an IPC commit. It checks
protected receipts and the sidecar first: absent holds are allowed, existing
uninstall holds are retained, and update/corrupt/unreadable holds refuse before
effects. It durably writes `/var/lib/surplushash/lifecycle.json`, disables/stops
the controller, stops the miner, and requires fresh empty-cgroup proof before
hugepage restoration and receipt-owned file/version/account removal. It creates
no lease and makes no controller request. Configuration is retained by default.
A partial removal failure leaves the system retired. Explicit reinstall with
`--clear-lifecycle-latch` clears any
retained uninstall lease before removing the retirement latch; it refuses to
erase an update hold or an unreadable record. Deleting the latch alone doesn't
clear the sidecar lease.

## Best-effort gaming flow

A gaming user calls `surplushash gaming-start`. The controller records the peer
UID in a `hooks` set and activates the gaming blocker. The user must later call
`surplushash gaming-end` to remove their UID from the set. Independently, the
existing gaming worker scans Steam reaper arguments once per second. Recognised
games or scan failures keep the gaming blocker active regardless of hook state.

This design trusts gaming users: a member of the `surplushash` group can block
mining indefinitely by never sending `gaming-end`. Only add users you trust.

### Gaming observation and account modules

`surplushash/gaming_scan.py` is the single automatic detector: a bounded,
standard-library-only adaptation of Lutris's pinned Steam reaper function,
recognising any numeric App ID. See `THIRD_PARTY_NOTICES.md` for GPL attribution.
`surplushash/gaming.py` retains NSS/name validation and fixed authenticated hooks;
there is no GameMode polling, session-completeness guard or log-reader fallback.

Each immutable scan carries a monotonic timestamp. The controller checks its
two-second freshness independently of worker completion, slow aggregate samples
and START authorization. Late out-of-generation CLEAR cannot erase a newer hold.
Successful no-match scans release only gaming, subject to all other blockers
and existing restart dwell. Genuine faults/stale results inhibit; normal process
disappearance is churn. Only one scan may be in flight; no scan backlog is queued.

`gaming.enabled` controls scanning; `gaming.users` grants existing hook-account
permissions, not scanner coverage. New setup needs no Steam, Lutris, GameMode,
session bus, user-home reads or per-game options. Legacy GameMode removal still
checks receipts and account/path ownership. Migration is documented in
`docs/gaming-integration-contract.md`; explicit old policies are not silently
changed into the new detector.

Best-effort misses are accepted limitations, not proof of game absence.
Non-Steam/unrecognised games, changed markers or surviving children may be missed.
Low priority does not guarantee zero contention. Actual gameplay, KDE/Gaming Mode
and hardware behavior remain pending owner testing, not certified by synthetic
fixtures. Historical completeness/admission investigations remain research only.

### Latency objectives

The system targets ≤1 second callback latency and ≤5 second empty proof from
trigger, including detection and queued job time. These are initial engineering
objectives subject to feasibility testing, not hard real-time guarantees. Actual
values depend on system load, detection queues, and job scheduling.

### Manual pause independence

Manual pause (`surplushash pause`) and gaming blockers are separate. Both must
clear for mining to start. Manual pause persists across controller restarts via
state file. `surplushash resume` clears only the manual pause and cannot bypass
an active gaming blocker.

## Battery evidence

Power state is observed concurrently from two independent sources:

- UPower D-Bus `OnBattery` property.
- `/sys/class/power_supply` inventory and `online`/`status` files.

The controller blocks mining if either credible source reports on-battery, or
if the inventory is unknown/stale. A desktop/UPS-only machine (confirmed no
battery) is allowed to mine.

## Deferred optional workflows

Public `config edit`, `update`, and `benchmark` are unsupported in experimental
v0.2: dispatch exits 2 before workflow imports or effects. `config show` remains
supported; unused CLI edit/benchmark adapters were removed during consolidation.
The internal benchmark mechanism remains, but is not public release
acceptance. Its controller flow is:

1. Calls `authorize()` to verify all blockers are clear.
2. Acquires the lifecycle update lease (which stops any current mining).
3. Sets `next_mode = benchmark`.
4. Submits a START job for `Mode.BENCHMARK`.
5. `__miner_exec__` receives a special benchmark config with no pools and no
   API, and runs XMRig with `--bench=1M`.

The benchmark authorization is single-use. A second authorization for the same
benchmark is denied.

## Runtime and deployer separation

The controller submits typed start and stop jobs through its nonblocking
`Jobs` port. The worker calls a `MinerBackend` to publish a protected
operation, request service activation or termination, and prove that the miner
workload is empty. The systemd adapter uses the fixed miner unit and its
`ExecCondition`. The worker consults the backend's hugepage lease capability
before enabling that mechanism. The controller's readiness port still waits
for protected IPC to bind before sending systemd `READY=1`.

`DeploymentPaths` groups logical application, configuration, state, service
unit, and runtime locations. The system deployment supplies the existing
absolute paths. `Tree` and `Layout` still validate protected paths and pin
distribution-specific redirects before file access.

The runtime is deployer-agnostic. It reads protected deployment descriptions and
configuration from fixed paths, but does not claim ownership of package manager
files or invoke imperative installers. An externally provisioned deployment
(future RPM/Nix package) can run the same controller contract without
`install.sh` or installer receipts.

The runtime entry point (`runtime.run()`) strips test environment variables
(`SURPLUSHASH_RUN_DIR`, `SURPLUSHASH_HWMON_ROOT`, `SURPLUSHASH_STATE_FILE`) before
accessing configuration. Protected paths come from fixed locations or explicit
deployment descriptions, not environment overrides. The runtime does not import
wizard or install command modules; it uses shared validation interfaces from
`deployment.py` and `install_manifest.py` for read-only integrity checks.

Runtime reads:

- `/etc/surplushash/config.toml` (public configuration, mode 0644)
- `/etc/surplushash/xmrig.json` (generated XMRig config with API token, mode 0640)
- `/etc/surplushash/deployment.json` (schema 1, deployment owner and layout)
- `/opt/xmrig/current` (managed binary symlink)

Runtime manages:

- `/var/lib/surplushash/` (runtime state, leases, manifests)
- `/run/surplushash/ipc/` (protected IPC socket)
- `/run/surplushash-miner/private/` (protected operation spec/benchmark config)
- systemd unit lifecycle (start/stop/authorize)

Runtime does not:

- Rewrite package manager files
- Chown package-owned directories
- Invoke `install.sh` or wizard
- Claim ownership of `/usr`, `/opt`, `/etc` package content

Native packaging remains deferred; the former proposal is preserved in
[Git history](https://github.com/SurplusHash/SurplusHash/blob/af7f2cf/docs/packaging-roadmap.md),
not shipped as an approved distribution channel.

## Hugepage lease and restore

Hugepages are optional and default to off. When enabled and a single NUMA node
is detected, the controller reserves 2MiB pages before starting the miner and
records a lease in `/var/lib/surplushash/hugepages.json`.

The lease contains:

- boot ID (so leases do not survive reboot);
- sysfs path;
- baseline count (before reservation);
- target count;
- applied count (what the kernel actually granted).

When the miner cgroup is confirmed empty, cleanup restores the baseline page
count. If the kernel does not honor the reduction, the lease remains and the
status output reports a degraded state.

## Install receipts and ledger

The installer uses a write-ahead ledger stored in
`/var/lib/surplushash/install-manifest.json`. Every created file, directory,
identity, group membership, and action is recorded. Uninstall removes only
recorded artifacts that still match their recorded SHA-256, ownership, and
mode.

This prevents uninstall from touching foreign files, pre-existing user-managed
XMRig installations, or user GameMode configuration that was merged rather than
created.

## XMRig manifest and path trust

`/opt/xmrig` is a managed tree. The manifest records every installed XMRig
version. The `current` symlink is always a relative link to one of the recorded
versions. `PathTrust` validates every path component with descriptors and
rejects symlinks, foreign ownership, or unrecorded directories.

Internal updates add a new version, repoint `current`, and optionally prune old versions.
Rollback points `current` back to the previous version.
These are retained internal research mechanisms, not supported public v0.2
upgrade/rollback workflows. Public upgrade/recovery/completion and in-place
reconfiguration entrypoints refuse before effects; never remove a hold to bypass
that refusal. Native packaging and benchmark are also deferred.

## Why no MSR in v0.2

MSR access would require either a kernel module, a setuid helper, or privileged
instructions. All of these increase the attack surface and could affect other
workloads. SurplusHash v0.2 deliberately excludes MSR optimisation. The rendered
XMRig config sets `rdmsr: false` and `wrmsr: false`, and the config schema
rejects any enabled MSR section.

## Reading list

- `surplushash/controller.py` — state machine
- `surplushash/controller_io.py` — IPC verbs and authorization
- `surplushash/runtime.py` — controller assembly and owner loop
- `surplushash/runtime_jobs.py` — serialized systemd jobs
- `surplushash/runtime_spec.py` — miner exec authorization
- `surplushash/lifecycle_lease.py`, `surplushash/lifecycle.py`: durable hold and retirement
- `surplushash/cli_uninstall.py`: retirement before receipt-owned removal
- `surplushash/state.py` — blocker registry
- `surplushash/ipc.py` — Unix socket transport
- `surplushash/power.py`, `surplushash/thermal.py`, `surplushash/gaming_scan.py` — automatic blockers
- `surplushash/install_ledger.py`, `surplushash/xmrig_manifest.py` — receipts
- `surplushash/xmrig_paths.py`, `surplushash/xmrig_layout.py` — path trust
- `systemd/surplushash*.service.in` — unit templates
