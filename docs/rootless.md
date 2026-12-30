# Rootless SurplusHash

Run the controller and XMRig under a dedicated unprivileged Linux account.
The host must allow that account to create a user namespace and a PID namespace.
Run `qa/rootless_probe.py --check-pid-namespace` under that account and in the
same environment to check namespace creation. A positive result is a prerequisite
for this backend. Workload shutdown requires separate lifecycle testing.

## Run and control the deployment

Use an existing SurplusHash Python environment and a trusted XMRig ELF executable.
Create a private deployment directory with mode `0700` and put a `config.toml`
with mode `0600` in it. Set `wallet`, `pool.host`, and the other pool settings
as appropriate. The default executable is `xmrig` in this directory. To use
another executable, set `xmrig.binary` to its absolute path. Use physical paths
without symlinks for both the deployment directory and the executable.

Set `gaming.enabled = false` on a headless NAS. Choose CPU mode `spare` or
`spare-capped` and keep `hugepages.enabled = false`. Prometheus blockers use the
same configuration as the system controller. Thermal and power monitoring use
the available sensor interfaces and retain their existing fail-closed behavior.

```sh
surplushash rootless --directory "$HOME/surplushash" run
surplushash rootless --directory "$HOME/surplushash" status
surplushash rootless --directory "$HOME/surplushash" pause
surplushash rootless --directory "$HOME/surplushash" resume
```

The `run` command stays in the foreground. Use Ctrl-C or SIGTERM to stop it.
Rootless mode launches XMRig at nice level 19 with its HTTP API, hugepages, and
MSR access disabled. Rootless management uses the deployment's private socket
and local state file. Pause survives a controller restart.

## Supervision and recovery

One controller and its watchdog share an instance lock for each deployment.
The watchdog gates every launch and checks a two-second lease renewed by the
controller's main loop. If the controller exits or stops renewing, the watchdog
kills the namespace's init process and waits for the kernel to tear down the
namespace. The watchdog never restarts XMRig on its own.

When termination is confirmed, the watchdog removes its pending marker. A
replacement controller can take the lock and resume policy evaluation. If
termination is unproven after a watchdog failure, the marker blocks activation
for the rest of that boot. Reboot before starting the deployment again.
