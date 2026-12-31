# Unreleased — standalone preview

- Add optional fixed-target standalone controller for Docker and systemd, preserving the existing AMP backend.
- Support direct TOML map changes with stopped-state and readback checks, local socket isolation, and target-bound rollback.
- Add standalone tests and deployment instructions. Live standalone BeamMP validation is pending.

# Changelog

## 0.1.0-beta.1 (unreleased)
- Map library, custom ZIP metadata and raster previews, admin-only uploads.
- Family account with map selection, mod search, per-map profiles and confirmed apply/restart.
- AMP instance and ADS-proxy API, verified configuration readback, serialized switches and recovery journal.
- Opt-in Linux graceful-exit hang workaround; waits for fresh console markers and AMP stopping state before invoking Kill.
- Demo init, archive validation and profile authorization improvements; separate tests for shutdown and current AMP API response structures.
- Initial Docker and Unraid template preparation.
