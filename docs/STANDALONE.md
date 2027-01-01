# Standalone server mode (experimental)

The existing AMP backend remains the default. Standalone mode is for an existing BeamMP server that reads its actual `ServerConfig.toml`. It does not install BeamMP, create authentication keys, provide AMP features, or take over other containers. It supports a dedicated Docker container or a native Linux systemd service with the configuration restrictions below. Test on a disposable server before using live data; the automated Docker target is a simulated process, not BeamMP itself.

## Security and prerequisites

- Back up the actual server directory, config and Resources before proceeding. Use a separate data directory for Garage, the same Resources directory as the target, and a private controller directory outside both. Never share these directories or run two dashboards against one server.
- The web dashboard is non-root, sees only Resources and its own data, and mounts the controller socket read-only (it can connect, but cannot create or replace the socket). It does **not** mount Docker's socket or the entire server directory.
- The separate network-disabled controller for Docker mounts the Docker socket. This grants effectively root-level host authority to the controller process even without privileged mode. Treat its image/code, configuration and host as trusted, and do not grant other services access to its socket or use it on a multi-tenant host. Only four fixed operations are supported: inspect, stop, start, and edit a validated map path. There is no shell/API passthrough. Review this source before installing; on hosts with Python 3.12+ you can run the controller directly instead of a root-capable container.
- A controller configured for one Docker container pins that container's ID; recreate the controller after deliberately replacing the target. A systemd controller binds to a single unit. A transaction journal pins that identity. If the target has changed, do not remove a pending journal to force recovery.
- Disable external auto-updaters, manual map edits, scheduled starts and any competing controller while switching. A race with an external administrator cannot be prevented. The app checks that the dashboard and controller see the same Resources inode and checks stopped state before ZIP/config changes.
- Environment variables override BeamMP TOML settings, and some Docker images regenerate configuration on launch. The controller rejects common map/resource environment overrides and incompatible bind/working directories. Admin must verify the image uses the actual mounted TOML unchanged (not an entrypoint-generated file, alternate config, wrapper or command-line override). Not all BeamMP images are compatible. Never point this at an AMP container.
- Docker's stop API is sent with infinite timeout (`t=-1`), honoring the container's configured stop signal. The dashboard times out separately and leaves the journal pending if safe shutdown cannot be confirmed. Forced termination is disabled by default; the only optional exception is the guarded ich777 workaround described below. Generic Docker and systemd never force-kill. If a server hangs without verified shutdown evidence, investigate the target logs and resolve it manually before admin recovery.
- Docker running with a healthy healthcheck (if supplied) or native service running is the best available readiness indication; it is **not** proof that BeamMP is accepting clients or loaded the requested map. Verify in game.

## Existing Docker server on Unraid or Linux

Use an already-running container that is dedicated to BeamMP. Its working directory must be a writable bind of the host server directory containing both `ServerConfig.toml` and `Resources/Client`. Nested mounts are rejected in this first beta. Inspect the target, without printing its secret environment:

```bash
docker inspect BeamMP --format '{{.Config.WorkingDir}}'
docker inspect BeamMP --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}'
```

Replace example paths and names below with the actual values. Do not use the AMP paths.

Download or clone the source at the v0.2.0-beta.1 tag and use `compose.standalone.yaml` (not the AMP compose file). On conventional Linux, substitute your server and manager directories (for example /srv/beammp and /srv/map-garage) for the Unraid example paths. Copy `.env.example` to `.env` and set the dashboard passwords, PUID/PGID matching the Resources owner, trusted BIND_IP, a free WEB_PORT, and:

```dotenv
DEMO_MODE=0
SERVER_BACKEND=standalone
TARGET_CONTAINER=BeamMP
TARGET_HOST_DIR=/mnt/user/appdata/beammp/server
TARGET_CONTAINER_DIR=/server
SERVER_RESOURCES_SUBDIR=Resources
MANAGER_DATA=/mnt/user/appdata/beammp-map-garage/standalone-data
GARAGE_CONTROL_DIR=/mnt/user/appdata/beammp-map-garage/control
PUID=1000
PGID=1000
STANDALONE_WAIT_SECONDS=660
GARAGE_IMAGE=ghcr.io/smorcus/beammp-map-garage:v0.2.0-beta.1
```

Create the new empty directories, substituting your real group and UID. The control directory must be root-owned and not writable by the dashboard.

```bash
install -d -m 0700 -o 1000 -g 1000 /mnt/user/appdata/beammp-map-garage/standalone-data
install -d -m 0750 -o root -g 1000 /mnt/user/appdata/beammp-map-garage/control
chmod 600 .env
docker compose -f compose.standalone.yaml pull
docker compose -f compose.standalone.yaml up -d --no-build
docker compose -f compose.standalone.yaml logs --tail=30
```

The commands above pull the same pinned release image for both components; check the release's Publish container workflow if the tag is not yet available. To build from reviewed source instead, omit GARAGE_IMAGE (local image default), then use `docker compose -f compose.standalone.yaml up -d --build`. Do not use the old v0.1.0-beta.1 AMP-only image for standalone. The dashboard should report Standalone and the correct current map. If it does not, resolve the controller error first. Switch with no players connected, inspect the server config and logs, and test joining a stock map and a known custom map. Do not run this controller and AMP simultaneously.

## Native Linux service (systemd, experimental)

Use Python 3.12+ on the host. This mode is not for unmanaged background processes or Windows. The service must run the BeamMP binary directly from its server directory, without map/resource environment overrides or config-generating wrappers. To avoid forced termination require `SendSIGKILL=no`, `KillMode=control-group`, `TimeoutStopSec=infinity` and no custom ExecStop directive. Example service settings (adapt your existing unit rather than replacing it blindly):

```ini
[Service]
Type=exec
User=beammp
Group=beammp
WorkingDirectory=/srv/beammp
ExecStart=/srv/beammp/BeamMP-Server
KillMode=control-group
KillSignal=SIGINT
SendSIGKILL=no
TimeoutStopSec=infinity
```

After reviewing and applying your service changes and reloading systemd, check that the unit starts/stops manually. Run the controller as a trusted host service with permission to manage only that unit and edit the server config; a root-run controller has host-level authority. Example foreground test (run as root on the trusted server; use your actual group, socket directory and unit):

```bash
install -d -o root -g 1000 -m 0750 /run/map-garage
CONTROLLER_MODE=systemd TARGET_SERVICE=beammp.service SERVER_DIR=/srv/beammp \
  CONTROL_SOCKET=/run/map-garage/garage.sock CONTROL_GID=1000 python3.12 standalone.py
```

Run the dashboard as an unprivileged user with that group, `SERVER_BACKEND=standalone DEMO_MODE=0 CONTROL_SOCKET=/run/map-garage/garage.sock`, `RESOURCES_DIR=/srv/beammp/Resources`, and a separate writable `DATA_DIR`. Alternatively bind those three locations into the dashboard container (socket directory read-only), using `CONTROL_SOCKET=/control/garage.sock`. No systemd or Docker socket is needed by the web app. For persistence, use a dedicated host service with root-owned code/config and a private runtime directory. Do not run the controller from a directory writable by the dashboard.

## References

- [BeamMP Server Manual: configuration and environment overrides](https://docs.beammp.com/server/manual/)
- [BeamMP server setup and map paths](https://docs.beammp.com/server/create-a-server/)
- [Docker Engine API 1.42](https://docs.docker.com/reference/api/engine/version/v1.42/)
- [Docker stop and indefinite timeout](https://docs.docker.com/reference/cli/docker/container/stop/)
- [systemd kill and graceful termination](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html)

## ich777 BeamNG-MP on Unraid (experimental compatibility profile)

The startup scripts inspected from an existing installation use `DATA_DIR=/beamngmp`, change into that directory, retain an existing TOML file, and launch BeamMP under tmux when the web manager is enabled. They check for updates at every start; back up the entire server directory, including the binary and version marker, before the first test. The wrapper's SIGTERM handler sends the console command `exit` and waits. The optional shutdown workaround below can address the observed BeamMP exit hang. Do not use the web manager or Docker UI to restart the server simultaneously.

With a dedicated existing ich777 container, verified startup scripts and no custom scripts or alternate launch arguments, set in the standalone Compose environment:

```dotenv
TARGET_PROFILE=ich777
TARGET_CONTAINER=BeamNG-MP
TARGET_HOST_DIR=/mnt/user/gameservers/beammp
TARGET_CONTAINER_DIR=/beamngmp
SERVER_RESOURCES_SUBDIR=Resources
PUID=99
PGID=100
```

Substitute actual paths and ownership. The controller validates the image name, stock entrypoint, empty command and GAME_PARAMS, DATA_DIR, ENABLE_WEBMANAGER=true, and the single expected bind mount. It explicitly sends SIGTERM with infinite Docker stop timeout and uses Docker's process-list API to avoid mistaking the updater or wrapper for a running BeamMP server. This is a process check, not a game readiness guarantee. Custom scripts baked into a modified image or written into the container cannot be independently ruled out; the administrator must verify them. This profile is based on the observed startup scripts. A real Unraid ich777 deployment running BeamMP 3.9.3 validated detection, graceful-stop delivery, timeout/journal preservation, and administrator recovery after a manual container kill. The revised controller with the optional workaround enabled subsequently completed a live map change, restart and game-client join on that server. Generic Docker and systemd were tested with simulated targets; not every server image or live custom ZIP/profile combination has been verified. This profile does not install or change the ich777 container itself.

### Optional verified-shutdown fallback (ich777 only)

If you reproduce the BeamMP 3.9.3 hang (the server prints its full shutdown sequence but its process remains alive), back up the server and opt in explicitly in the standalone Compose environment:

```dotenv
TARGET_PROFILE=ich777
STANDALONE_SHUTDOWN_WORKAROUND=1
STANDALONE_WAIT_SECONDS=660
```

Leave this off on other images and if graceful stops work normally. In this mode the controller:

1. Pins the Docker container ID and captures its running generation (Docker start timestamp, main PID, and unique BeamMP PID) plus the current byte position and inode of the actual `Server.log`.
2. Requests the ordinary graceful SIGTERM stop with no Docker timeout kill. It watches bounded timestamped Docker stdout and checks independently that the shutdown sequence was appended to `Server.log` after the captured position. This guards against old shutdown messages replayed by the wrapper's startup log tail.
3. Requires a fresh exact `> exit`, graceful-shutdown message, the ordered nine subsystem shutdown messages, and final `Shutdown.` from the observed BeamMP format. It waits **at least 60 seconds after observing this evidence**. Immediately before a single SIGKILL request it revalidates the process identity, fresh shutdown evidence, active stop request, and operation deadline.
4. Waits for the stop request to finish and for Docker to confirm the container is stopped, with no active PID or restarting state, before the dashboard moves any ZIPs or changes TOML. If the evidence is missing, logs are unavailable/rotated, the identity changes, or the deadline passes, it does **not** force-stop on timeout alone.

Force-killing can interrupt unfinished cleanup even after Shutdown is printed. This is an opt-in compatibility workaround, not proof that all server writes are complete. Use only a dedicated backed-up server and trusted mods, and do not operate it simultaneously from another manager. If the server's format changes or it exits while a wrapper remains stuck, the fallback may refuse to kill; manually investigate and use journal recovery.

Map switch, apply-and-restart, and administrator recovery now run in a single background job. The dashboard remains responsive: users can sign in, refresh, inspect the last consistent map/mod catalog and see live progress. Switches and other mutations are blocked during a job. Previews may be temporarily unavailable on a newly loaded page while files are being changed. The browser does not have to remain open; after a dashboard process restart, an unfinished journal still requires administrator recovery. Do not recreate either manager component mid-operation.

For clients integrating the private dashboard HTTP API, restart/recovery POSTs return HTTP 202 with an operation ID; poll authenticated `GET /api/progress` until the operation is no longer active, then check its `ok` and refresh `GET /api/state`. A concurrent mutation is rejected with HTTP 409.
