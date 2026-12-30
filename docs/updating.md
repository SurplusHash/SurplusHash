# Update an unprivileged installation

0.6.0 requires a fresh installation in a new directory. There is no migration
from earlier experimental releases.

For later releases, preserve the current app directory and config. Review the
new release notes and use the independently trusted staging script from
[the installation guide](rootless.md#offline-installation-from-a-signed-bundle)
to verify and unpack the new archive into a new versioned directory. The
detached signature must verify against the pinned application signing key.

Stop the current foreground controller and wait for it to exit. If
`workload.pending` remains, resolve the termination issue before restarting.
Update your private launcher to reference the newly staged app and start
the controller using the same state directory if the new version supports
its configuration. Check status and the foreground logs. To roll back, stop
the controller, confirm termination and point the launcher back at the
previous authenticated tree and its compatible configuration.
