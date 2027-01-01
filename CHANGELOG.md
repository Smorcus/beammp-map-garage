# Changelog

## v0.2.0-beta.1 — standalone Docker beta

- Add optional fixed-target standalone controller for Docker and systemd, preserving the existing AMP backend.
- Support direct TOML map changes with stopped-state and readback checks, local socket isolation, and target-bound rollback.
- Add standalone tests and deployment instructions. On real ich777/Unraid, timeout and administrator recovery passed after a manually resolved BeamMP shutdown hang; the revised controller subsequently completed a real map switch/restart and in-game connection with the workaround enabled. Live custom-map/profile switching on standalone is not separately confirmed.
- Run switch, profile apply/restart, and recovery in background jobs; keep login and progress responsive, keep mutation locking, and recover from interrupted transactions.
- Opt-in ich777-only stuck shutdown fallback with fresh Docker stdout and appended Server.log corroboration, same running generation/PID checks, and a 60-second grace period before a single kill attempt. No generic Docker or systemd force-stop.
- Add shutdown sequence, stale log/replay, process identity, timeout, and background-operation regression tests; real Docker smoke test uses a synthetic stuck server.

## v0.1.0-beta.1
- Map library, custom ZIP metadata and raster previews, admin-only uploads.
- Family account with map selection, mod search, per-map profiles and confirmed apply/restart.
- AMP instance and ADS-proxy API, verified configuration readback, serialized switches and recovery journal.
- Opt-in Linux graceful-exit hang workaround; waits for fresh console markers and AMP stopping state before invoking Kill.
- Demo init, archive validation and profile authorization improvements; separate tests for shutdown and current AMP API response structures.
- Initial Docker and Unraid template preparation.
