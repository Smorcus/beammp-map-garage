# Security policy

This beta is for trusted local networks and single-instance operation only. Do not expose it or AMP to the public Internet. Use a VPN or trusted HTTPS reverse proxy for remote management. Never use an AMP super-admin account. Limit the dashboard's filesystem access to the BeamMP Resources directory and dedicated writable manager data. Run as a non-root UID/GID matching the folder permissions. Never mount the Docker socket, host root, or full AMP directory.

The family role may select any valid installed ZIP/profile and restart the dedicated game server; it is not a content moderation system. Only admins may upload archives or recover an interrupted transaction. Mods can contain code; only install mods from trusted sources. ZIP inspection is structural, not malware scanning or a game compatibility guarantee.

Report potential vulnerabilities privately using the repository's security reporting feature if enabled; otherwise open a minimal issue asking for private contact without including exploit details, secrets, or personal information. Do not post credentials or transaction/config dumps in issues.


Standalone mode introduces a separate privileged controller. Read [standalone security requirements](docs/STANDALONE.md). The dashboard never receives the Docker socket; the controller itself is trusted with host-level Docker authority. Keep the controller socket private.
