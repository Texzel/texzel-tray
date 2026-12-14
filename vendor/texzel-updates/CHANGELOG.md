# Changelog

This project follows semantic versioning. A `0.x` version may still break between minors. A change to the layout of the repository folder or to the custom target fields is breaking, because every client reads them.

## 0.2.0

* `delegate-extensions` command: adds, removes or replaces the Texzel extension keys of the `extensions-verified` delegation in `targets.json` from minisign public key files (one or two keys, for rotation). `status` lists the key ids.
* `revoke-list` command: publishes the official revocation list as the target `ext/revoked.yaml` of the `extensions-verified` role, with role metadata signed by the Texzel extension key (a minisign secret key file, or an age encrypted TUF key). The list is checked first with the rules of texzel-ext (a higher `version`, entries with `id` and `sha256`, `expires` optional, never more than 90 days after signing). `refresh` now lists the role in the snapshot, and keeps it there, so the nightly refresh gives the list its freshness and nobody signs it again. `refresh` warns when the role is not signed by the current extension keys or runs out within 60 days. `verify` and `bundle` include the list. `status` shows the role and the list version.
* New dependency: `pyyaml`, to check the list before it is signed.
* Development dependency: `httpx`, for the tests that read the keys back with texzel-ext.

## 0.1.0

First version.

* `keygen`, `init`, `stage`, `add`, `sign`, `renew`, `rotate`, `refresh`, `bundle`, `verify` and `status` commands.
* Root with 2 of 3 keys, targets, snapshot and timestamp roles, Ed25519 everywhere, consistent snapshots.
* Private keys are age encrypted files, opened in memory only.
* Systemd user unit and timer for the daily refresh in `deploy/`.
