# Foreground architecture

The controller runs as the dedicated Linux account. Its main thread owns
policy state and prioritizes safety events over IPC and miner job completions.
Workers read power, optional thermal and Steam observations, and any configured
external policies. Unknown or expired authorization prevents a launch. A
serialized miner job worker requires proven workload vacancy before it can
publish a new operation. The controller checks the generation and recent
observations again at the namespace launch gate.

The private deployment directory holds config.toml, persisted manual pause,
the instance lock, a boot marker and the control socket. The controller opens
the configuration without following links and verifies the opened file's
ownership and permissions. The miner uses a pinned executable descriptor and
a sealed memfd for the generated configuration. It runs without huge pages,
MSR tuning, HTTP control or host capabilities. The control socket is mode 0600
and checks peer UID.

The watchdog holds the instance lock while creating a user and PID namespace.
It verifies the workload identity and uses a short gate deadline and expiring
boot-time lease. If the controller exits or stops renewing, it kills and reaps
the PID namespace init, which terminates the namespace descendants. The
workload arms a parent-death signal before it can exec. If the watchdog dies
abruptly, a same-boot marker prevents a second controller from assuming
cleanup is complete. A later boot clears that marker. Child identity and
wait status prevent signalling a reused PID.

The controller and launcher refuse real or effective UID 0. There is no
system service dependency or privileged fallback. PID namespaces contain
process lifetimes. They do not isolate the filesystem or network, so only run
an independently trusted miner under the dedicated account.
