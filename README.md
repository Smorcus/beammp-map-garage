# BeamMP Map Garage

![Map Garage icon](assets/icon.svg)

**Status: v0.2.0-beta.1 — standalone Docker and AMP beta.** Independent project, not affiliated with BeamMP, BeamNG, CubeCoders or Unraid. Read the [security guidance](SECURITY.md) before a live install.
A small, self-hosted map and mod dashboard for privately managed BeamMP servers. The default AMP mode runs beside CubeCoders AMP, not inside it. The dashboard itself needs no Docker socket, SSH, external web service, or public-facing account; the optional standalone Docker controller separately uses the Docker socket.

## Server management modes

AMP remains the default. An experimental standalone controller supports dedicated Docker containers and native systemd services without AMP. See [standalone setup, limitations and security requirements](docs/STANDALONE.md). A real ich777/Unraid installation running BeamMP 3.9.3 successfully switched maps, restarted and accepted a game client with the updated controller; timeout protection and administrator recovery were also exercised. Direct Docker compatibility is tested with a simulated server, and native systemd is experimental. Other images and real standalone custom-map/profile combinations require local validation.

## Install the tagged container

The v0.2.0-beta.1 image contains both the dashboard and standalone controller. Published image: `ghcr.io/smorcus/beammp-map-garage:v0.2.0-beta.1`. The [release page](https://github.com/Smorcus/beammp-map-garage/releases/tag/v0.2.0-beta.1) and associated Publish container workflow indicate when the tag is available. Use a version tag, not an unpinned latest image.

- **AMP or isolated demo:** follow the source Compose instructions below, or use the published image in the Unraid Docker GUI with the same non-root user, resource/data mounts, and app environment. The staged [Unraid template](unraid/beammp-map-garage.xml) is specifically for demo/AMP.
- **Standalone Docker on Linux or Unraid:** follow [the two-service Compose setup](docs/STANDALONE.md). Only the network-disabled controller receives Docker socket access; never give the web dashboard that socket. Both services must run the same version.
- **Native Linux systemd:** see the experimental host-controller instructions in the standalone guide.

Back up the actual server first, and test switches on a dedicated server with no clients connected. Existing v0.1.0-beta.1 deployments do not have to upgrade immediately.

## What it does
- Lists stock maps from the documented BeamMP map paths; optionally discovers additional official maps and images from a read-only BeamNG game levels ZIP directory.
- Discovers custom maps in both active and staged ZIPs using `levels/<map>/info.json`. Reads titles and embedded raster previews without extracting archives. Missing previews use a neutral placeholder.
- Admin uploads ZIPs directly to a disabled staging directory. No existing archive is overwritten. Family users can browse maps, change installed mod profiles, and apply/restart, but cannot upload mods or recover transactions.
- Each map can have an explicit client ZIP profile; its own custom map archive is mandatory. Default profile keeps currently active non-map ZIPs, excluding other discovered map archives. Dependencies are not inferred; configure them explicitly.
- Switches via the selected backend: stop -> verify stopped -> move ZIPs -> update AMP settings or standalone TOML -> read back -> start -> wait for reported readiness. A single background job carries out switch, apply-and-restart, and recovery while login and progress remain available. A transaction journal records the previous configuration and ZIP locations; on a failure the manager attempts rollback. If rollback cannot be confirmed, the next switch is blocked until an administrator recovers it.
- No files are removed from the library. Only ZIPs are moved between `Resources/Client` and `Resources/MapManagerDisabled`. Server-side Lua plugins are untouched.

## 1. Try the isolated demo first (Unraid)
Clone or extract the source into a directory such as `/mnt/user/appdata/beammp-map-garage/source`. In Unraid's terminal:

```sh
cd /mnt/user/appdata/beammp-map-garage/source
cp .env.example .env
mkdir -p /mnt/user/appdata/beammp-map-garage/{demo-resources,demo-data}
chown 1000:1000 /mnt/user/appdata/beammp-map-garage/{demo-resources,demo-data}
chmod 700 /mnt/user/appdata/beammp-map-garage/demo-data
chmod 600 .env
nano .env
```

Set ADMIN_PASSWORD (unique, minimum 12 characters) and optionally a distinct FAMILY_PASSWORD (minimum 12 characters; blank disables family login), set BIND_IP to your Unraid LAN IP if you want to access it from another PC, and leave DEMO_MODE=1. Default port is 8097. If port 8097 is in use, set WEB_PORT to another port. The example binds localhost by default; it will not be accessible from another PC until you change BIND_IP.

```sh
docker compose up -d --build
docker compose logs --tail=50
```

Open `http://YOUR-UNRAID-LAN-IP:8097`. Choose Administrator or Family and enter that role's password. Demo mode supplies sample custom map metadata and simulates AMP state, but **ZIP moves are real**, so use the dedicated demo folder. A demo map is generated locally; it is not a playable game map.

If your Unraid installation lacks the Compose command, install Docker Compose using a supported Unraid method or build the image with `docker build -t beammp-map-manager:local .` and add a custom Unraid Docker container using the configuration below.

## 2. Connect your actual AMP instance
**Do not use the ADS controller URL** unless it is explicitly proxying the BeamMP instance's own API. We need the individual BeamMP AMP web UI/API address (not the BeamMP game port). An instance in a nested AMP Docker network may not have an externally reachable web port. In that case expose the instance's web/API endpoint only to the dashboard's trusted local network, or put the dashboard on a network that can reach it. Don't expose it to the internet.

1. In AMP, open the BeamMP instance and its file manager. Locate `beammp/serverfiles/Resources/Client`. CubeCoders' published template uses `./beammp/serverfiles/` as the base directory. Your actual host path depends on the AMP container's volume mapping. In Unraid's Docker settings inspect the AMP appdata mount; find the same Resources directory on the host. Do not guess the instance name. **Back up the entire BeamMP instance/config and Resources before the first live change.**
2. Create a dedicated AMP service account with access to the target BeamMP instance only (and the access required by ADS for its proxy, if applicable). In the **BeamMP instance**, not the ADS controller, create a role with these individual permissions observed on the tested installation:
   - `Settings.Meta.GenericModule.Map`
   - `Settings.Meta.GenericModule.CustomMap`
   - `Core.AppManagement.StartApplication`
   - `Core.AppManagement.StopApplication`
   - `Core.AppManagement.ReadConsole` (only needed for the optional shutdown workaround).
   Keep broad settings, user administration, file manager, console input and super-admin permissions disabled. Assign the role to the dedicated account. Set a unique credential. Do not share this credential with family users.
3. Open AMP's `/API` documentation while authenticated. Confirm Core/Login, GetConfig, SetConfig, GetStatus, Start and Stop. The tested BeamMP template returned `Meta.GenericModule.Map` and `Meta.GenericModule.CustomMap` from GetConfig, including Node, CurrentValue and ReadOnly. The app validates explicitly configured nodes through GetConfig; it can also attempt discovery via GetSettingsSpec on older API shapes. If the instance is exposed only via ADS, inspect a legitimate instance-specific request in the AMP browser Network panel. The observed URL pattern was `http://AMP-HOST:PORT/API/ADSModule/Servers/INSTANCE-UUID/API/Core/GetStatus`. Set AMP_URL to the prefix ending at INSTANCE-UUID (not the final /API/Core). Authenticate directly to the proxied BeamMP instance. Do not use an ADS controller session token for the instance or paste session tokens into support requests.
4. Stop the demo dashboard (`docker compose down`). Create a fresh data directory such as `/mnt/user/appdata/beammp-map-garage/live-data` owned by the UID/GID that can also write to AMP Resources. Do not copy the demo journal/profiles to live data.
5. Update .env:
   - DEMO_MODE=0
   - BEAMMP_RESOURCES=actual host Resources directory containing Client (not Client itself)
   - MANAGER_DATA=/mnt/user/appdata/beammp-map-garage/live-data
   - AMP_URL=the actual reachable BeamMP instance URL
   - AMP_USERNAME and AMP_PASSWORD (or AMP_TOKEN only if your version supports that login flow)
   - AMP_MAP_NODE and AMP_CUSTOM_MAP_NODE verified in the previous step
   - AMP_SHUTDOWN_WORKAROUND=0 initially; opt in only if needed
   - PUID/PGID=the actual owner or authorized writer of the mounted Resources folder (adjust demo folder permissions as needed)
   - keep your unique dashboard passwords.
6. Start with `docker compose up -d --build`. The dashboard's status card should read “Map configuration verified” and show the correct current map. If it does not, **do not attempt to force a switch.** Fix connectivity or nodes first. If your current map or Custom Map Name is blank, set a valid stock map in AMP before attempting dashboard switching. Check the API's live values and verify the mounted folder is the SAME instance. The dashboard cannot independently prove this mapping.
7. With no players connected, select a stock map and confirm the restart. Watch the AMP console and verify the map in BeamMP. Then try a known working custom archive. Once confirmed, give family users the dashboard URL and family password only.

For a read-only inspection of the exact settings nodes, you can run:
```sh
docker compose exec beammp-map-manager python -c 'import app; a=app.amp(); n=a.settings(); print("Settings nodes:",n,"State:",a.status(),"Current map:",app.current(a,n))'
```
This does not stop/start the server or change any configuration.

### Unraid Docker GUI alternative
Use the published version-tagged image above, or build the local image as above. Add a custom container; map container TCP port 8080 to host 8097; bind `/resources` to the correct Resources host directory and `/data` to your manager data directory (both RW); add environment variables from .env (BEAMMP_RESOURCES, MANAGER_DATA, PUID, PGID, BIND_IP, WEB_PORT are Compose substitutions, not required by the app). Set extra parameters `--user 1000:1000 --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp` substituting the actual UID/GID. Restrict the published port to your LAN; Compose is preferred because it already defaults to loopback binding.

### Optional official map previews
Copy your own BeamNG installation's `content/levels` ZIP directory to a trusted host path, or mount an accessible copy read-only. Add a third volume under volumes in compose.yaml:
```yaml
      - /mnt/user/path/to/levels:/stock-levels:ro
```
Set `STOCK_LEVELS_DIR=/stock-levels` in .env and recreate the dashboard. Stock maps work even without this directory; the base list is built in. Newly discovered official maps not in the published AMP template use the template's Custom Map Name path mechanism. The current stock list includes Snowy Mountain from BeamMP's docs.

## Optional workaround for stuck BeamMP Linux shutdowns
On the verified BeamMP v3.9.3 Linux deployment, AMP successfully sent a graceful Stop, but the process sometimes hung after emitting its final shutdown message. [BeamMP issue #491](https://github.com/BeamMP/BeamMP-Server/issues/491) tracks this behavior; [AMP 2.8 release notes](https://discourse.cubecoders.com/t/amp-proteus-2-8-0-release-notes/40953) explain its longer graceful timeout.

Only if you reproduce the hang, confirm the actual instance API offers Core/GetUpdates (with ConsoleEntries including Timestamp, Source, Type and Contents), Core/Kill (requires Stop Application), and grant the Read Console permission. Then set AMP_SHUTDOWN_WORKAROUND=1. The app sends Stop, ignores stale and unrelated console records, requires the fresh graceful-shutdown and final Shutdown messages, waits ten seconds, and only invokes Kill once if AMP still reports state 40 (stopping). It will not force kill based on a timeout alone. If console data is unavailable it waits normally; the live stop allowance is at least 660 seconds. ZIP moves only follow a verified state 0. A forced termination still carries risk, so leave the workaround disabled unless needed. Keep clocks synchronized and do not permit external scheduled starts during a switch.

## Operation
- A family user signs in and selects a map; a confirmation warns about disconnecting players. All installed maps are available to family users, including staged maps approved/uploaded by the administrator.
- Both admin and family can select Configure mods on a map card or use Garage tools. Search the installed ZIP list; Enable all addons excludes archives identified as maps, and Disable all optional ZIPs leaves the required map archive selected. Other map ZIPs may still be explicitly selected. An unset profile retains existing non-map client ZIPs and activates the selected map archive. Use an explicit profile for map dependencies, shared vehicle packs, or if you want zero extra mods. Save Profile does not restart or alter the live server until the next map switch. Apply & restart saves the profile and loads its selected map immediately, using the same confirmed transaction. A saved profile persists even if applying it fails.
- Uploads must be ZIPs with ordinary filenames, up to MAX_UPLOAD_MB (default 4096). Duplicate archive entries, path traversal, encrypted entries and symlinks are rejected. A free-space check is made before upload; concurrent external writes can still consume that space. Upload consumes disk space; ensure there is enough room. A structurally valid ZIP is not necessarily a compatible or safe game mod: only admins should upload mods from sources they trust. This checks archive layout, not all CRCs or game compatibility. A map with a nonstandard layout may be listed as a non-map ZIP; verify the internal mission path using BeamNG's console or repack appropriately.
- If a switch is interrupted, wait until the managed server is fully stopped or Ready; then use Recover interrupted switch as admin. If the selected backend or file permissions fail, correct them first. If recovery still fails, inspect the backend and the saved transaction.json in the manager data folder before manually restoring. Do not delete the journal just to bypass protection.
- Switches are serialized for this single dashboard process. Do not make concurrent changes via AMP, Docker, systemd, other dashboards, or external sync jobs. Disable scheduled tasks that could start the application during a map swap. Do not run multiple map manager replicas.
- Status indicates the backend's reported readiness, not a successful client join or actual map render. No player count is shown because BeamMP's generic AMP template may not expose reliable player counts. A switch intentionally starts the server even if initially stopped; rollback restores the initial running/stopped state.
- Operations may take several minutes. Restart/recovery tasks run in the background; you may safely refresh, sign out, or close the browser. Follow the live progress; do not recreate either manager container during a switch or retry while an operation is active. The journal prevents unsafe duplicate transactions.
- Keep the service LAN-only. HTTP is cleartext; for remote access use a trusted VPN or HTTPS reverse proxy and set SECURE_COOKIE=1. Do not port-forward this service or the AMP panel. Keep .env and data private; the app has two local roles, not an enterprise identity provider. This is intended for a small trusted household network.

## API evidence and limitations
Published references (checked December 29, 2026):
- CubeCoders' API client documentation: https://github.com/CubeCoders/ampapi-node — instance API discovery and login.
- CubeCoders wiki: https://github.com/CubeCoders/AMP/wiki/Developers:-How-do-I-start-working-with-AMP%27s-API — JSON POST with SESSIONID.
- Generated API binding source: https://docs.rs/ampapi/latest/src/ampapi/modules/core.rs.html — GetSettingsSpec(), GetConfig(node), SetConfig(node,value), GetStatus(), Start(), Stop().
- CubeCoders' BeamMP template: https://github.com/CubeCoders/AMPTemplates/blob/main/beammpconfig.json — Map enum includes literal {{CustomMap}}; CustomMap accepts full /levels/.../info.json path.
- Template base directory: https://github.com/CubeCoders/AMPTemplates/blob/main/beammp.kvp
- BeamMP mod instructions: https://docs.beammp.dev/en/server-owners/mods.html
- BeamMP stock map paths: https://docs.beammp.dev/en/server-owners/configuration.html
- Community AMP state mapping: https://github.com/soynx/amp-cubecoders-exporter/blob/main/examples/grafana-dashboard.json — 0 Stopped, 20 Ready, 100 Failed.

Live verification (December 2026): the original dashboard and subsequent patches were exercised on one real Unraid/AMP deployment using the instance-specific ADS proxy, including GetConfig readback, map switches, mod placement, rollback/recovery, and successful connection to a custom map. The BeamMP Linux v3.9.3 shutdown workaround was also tested end-to-end. The standalone beta was also exercised on a dedicated real Unraid ich777 container, including a successful map change, restart and in-game connection after the timeout/recovery failure test. Standalone custom maps and mod-profile changes were covered by automated catalog/transaction tests rather than a separately confirmed live play session. Generic Docker and systemd are not certified against every image or distribution. The automated suite uses mock AMP HTTP calls and simulated lifecycle transitions; it does not contact a real AMP instance. GitHub Actions passed all nine Python tests, JavaScript syntax checking, the Docker image build, and a fresh non-root/read-only demo installation including a family profile apply/restart in [test run 1](https://github.com/Smorcus/beammp-map-garage/actions/runs/53042518537). This does not replace a clean live AMP/Unraid test of the hardened candidate. Python app and JavaScript syntax were checked, and automated tests can be rerun with:
```sh
python -m unittest discover -s tests -v
```
The updated candidate passed all 22 Python tests, JavaScript syntax, image build, AMP-mode demo and direct-Docker and guarded ich777 shutdown/restart smoke tests using simulated BeamMP processes in [standalone CI](https://github.com/Smorcus/beammp-map-garage/actions/runs/53066425204). Python 3.12+; no third-party Python dependencies. To test a built image: `bash scripts/smoke-docker.sh beammp-map-garage:local`. See [Unraid template staging](unraid/README.md) for the release workflow.
