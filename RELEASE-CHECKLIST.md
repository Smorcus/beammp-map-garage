# BeamMP Map Garage — release gate
Working draft; not a publish-ready repository yet.
- Import and compare the exact working Boonana source; exclude all .env files, real instance IDs, credentials, user data, backups, mod ZIPs and screenshots containing private information.
- Confirm owner identity, repository name, license and support channel.
- Verify AMP direct and ADS proxy login, exact node names, response shapes, lifecycle calls, read-console permission and forced shutdown opt-in; document verified versions and caveats.
- Validate safe fresh-marker shutdown logic, no Kill on missing/stale markers, status readback and rollback including failure cases; extend tests.
- Validate upload size limits, ZIP paths and metadata limits, archive collisions, data permissions, symlink rejection, mod profile scope, authentication/cookie policy and LAN-only operation.
- Test an entirely fresh demo install, a clean live deployment with test data, and interrupted transaction recovery. Verify non-root UID/GID, read-only root, minimum bind mounts and no Docker socket.
- Run Python unit/integration tests and JavaScript syntax checks. Build and scan a Docker image.
- Generate original icon and screenshots using demo/synthetic maps only; do not ship BeamNG/BeamMP assets or personal server data.
- Create private source repository for review; add approved OSI LICENSE with actual owner. Publish source and tagged image only after review. Ensure GHCR image is public and pulls anonymously.
- Create dedicated public Unraid template repository with root LICENSE and ca_profile.xml, actual owner URLs and template icon; confirm profile wording.
- Validate XML and scan at https://ca.unraid.net/submit and review listing before submission. Agree to Unraid submission terms as owner.
- Maintain an issue tracker, support forum thread if appropriate, changelog and upgrade instructions.
