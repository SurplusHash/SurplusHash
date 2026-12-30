# SurplusHash

SurplusHash runs XMRig at low priority when the configured safety policies allow
it. Version 0.6.0 runs entirely under a dedicated unprivileged Linux account.
It requires Python 3.11 or newer and a kernel that lets that account create user
and PID namespaces. Systemd is optional. This can work on QNAP with a compatible
kernel, Python, procfs, and filesystem. Run the capability probe on the target.

Version 0.6.0 requires a fresh installation. Earlier releases were experimental
and are unsupported.

## Install and configure

Follow the [signed offline installation guide](docs/rootless.md) to stage the
release archive and provision a separately verified XMRig binary. Everything
lives in account-owned directories. The archive includes the locked Python
dependency and installation can be performed offline without pip.

Create a mode-0600 `config.toml` in your mode-0700 deployment directory.
Replace the pool, wallet, and executable path with your own values.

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

[xmrig]
binary = "/absolute/physical/path/to/bin/xmrig"
```

| Configuration | Purpose |
| --- | --- |
| `version` | Schema version, currently 1 |
| `wallet`, `donate_level` | Pool identity and XMRig donation percentage (default 1) |
| `pool.host`, `pool.port`, `pool.tls`, `pool.worker` | Pool endpoint and worker (defaults 3333, false, and surplushash) |
| `cpu.mode`, `cpu.max_threads_percent` | `spare` uses normal XMRig thread selection. `spare-capped` passes XMRig a maximum thread hint (default 75). Both launch at nice 19 |
| `gaming.enabled` | Best-effort Steam activity detection (default true). Disable explicitly on dedicated headless hosts |
| `thermal.enabled`, `thermal.pause_c`, `thermal.resume_c` | Optional readable hwmon sensor guard (defaults false, 85°C and 75°C) |
| `power.maintenance_mode` | Opt into the existing AC and low-discharge exception (default false) |
| `controller.min_dwell_seconds` | Delay after an automatic stop before starting again (default 60) |
| `xmrig.binary` | Absolute trusted ELF executable path (defaults to `xmrig` in the deployment directory) |
| `external.enabled`, `external.policies` | Optional [Prometheus-compatible blockers](docs/external-policies.md) for spare capacity and other conditions |

Every enabled external policy must hold a fresh authorization. Unknown results,
timeouts and expired authorizations inhibit mining. SurplusHash can query any
compatible endpoint and needs neither Prometheus nor Node Exporter installed.

## Run

From the dedicated account, using the launcher from the installation guide:

```sh
surplushash --directory "$HOME/surplushash/state" run
surplushash --directory "$HOME/surplushash/state" status
surplushash --directory "$HOME/surplushash/state" pause
surplushash --directory "$HOME/surplushash/state" resume
```

`run` stays in the foreground and logs to the terminal. Stop it with Ctrl-C or
SIGTERM. Pause persists across restarts. Resume clears the manual hold. Current
power, gaming, temperature and external policies still govern mining.

The independent watchdog uses a short lease and verified PID namespace identity
to terminate the workload and all its descendants after controller failure or
suspension. The namespace provides process lifecycle containment. Filesystem
and network access remain those of the dedicated account. See the
[architecture and security model](docs/architecture.md).

## Troubleshooting and updates

Use the [capability probe and lifecycle smoke test](docs/rootless.md#acceptance-test)
before mining, especially on QNAP. A denied namespace probe means the host
cannot run the workload with its current kernel policy. If status lists an
unknown power or external blocker, check the account's access to the data
source. A same-boot `workload.pending` marker reports unproven termination.
Preserve it and reboot before retrying.

[Stage and verify a new signed archive](docs/updating.md) before switching the
launcher to it. See [Contributing](CONTRIBUTING.md) for tests and
[the changelog](CHANGELOG.md) for release notes.
