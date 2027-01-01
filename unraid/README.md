# Unraid template staging

This single-container template is for v0.2.0-beta.1 AMP and isolated demo mode; standalone Docker uses [the separate Compose guide](../docs/STANDALONE.md) because the trusted controller needs its own restricted local socket and host-level Docker authority. Never mount Docker's socket into the web app.

The image must be published and anonymously pullable before Community Applications submission. For demo mode, pre-create the two empty dedicated directories with permissions matching the template's default non-root user (Unraid nobody:users, UID 99/GID 100):

```sh
install -d -m 0770 -o 99 -g 100 /mnt/user/appdata/beammp-map-garage/demo-resources
install -d -m 0700 -o 99 -g 100 /mnt/user/appdata/beammp-map-garage/data
```

Use a unique admin password (12+ characters) and leave demo mode enabled for the initial test. For live AMP, use a fresh data folder and verified Resources mount, adjust the template's `--user` extra parameter to the actual authorized UID:GID, set the dedicated restricted AMP credentials and verified URL/settings nodes, back up the live server, and confirm connectivity before switching. Do not expose the dashboard or AMP panel to the Internet.

To list in Community Applications, place the template, MIT LICENSE and ca_profile.xml in a dedicated public template repository. Review permissions and the profile, test a clean template install on Unraid, and run the Community Apps Validate and Scan steps before submitting through https://ca.unraid.net/submit. A staged template is not an approved Community Applications listing.