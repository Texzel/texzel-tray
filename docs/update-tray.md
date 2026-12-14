# Update the tray

The tray can check for a new version and install it. It never installs by itself. You start every install.

An update is safe in five ways:

1. The tray reads a signed list of releases and trusts it only if the Texzel keys signed it, it is fresh, and it is not older than a list the tray saw before.
2. The tray checks the file against that list (its size and its SHA-256) and checks its dependencies by hash.
3. The new version goes in its own folder. The version you have is not touched.
4. The tray starts the new version once to test it.
5. If the new version does not start, the tray goes back to the old one.

## Commands

```
texzel-tray update --check       look for a new version, install nothing
texzel-tray update               look, ask, then install
texzel-tray update --yes         install with no question
texzel-tray update --rollback    go back to the previous version
texzel-tray update --json        print the result as JSON
texzel-tray update --mirror URL      use this update server for this run (repeat it for more, in order)
texzel-tray update --channel beta    use this channel for this run
texzel-tray check                test that this install starts
texzel-tray --version            say which version this is
```

A new version starts after you restart the tray.

### Exit codes of `update`

| Code | Meaning |
| --- | --- |
| 0 | Done, or nothing to do. You have the newest version, or the update or the rollback worked. |
| 1 | Refused or failed. The version you have is kept. The reason is printed. |
| 2 | You did not say yes. Add `--yes` to install. |
| 3 | The new version did not start. The old version is back. |
| 4 | No check was made. Checks are off, no server answered, or the signed list could not be trusted. |
| 10 | An update is ready. Only `--check` gives this code. |

With `--json`, the same code is in the field `exit_code`. Progress lines go to the error output, so the output stays valid JSON.

## The window and the icon

Open Status in the window. The Update section has these parts:

* "Check Now" asks the update servers at once.
* "Update" shows only when a new version is ready. It does the same as `texzel-tray update --yes`.
* "Go Back" shows after an update, and its tooltip names the version. It does the same as `--rollback`.
* A warning says why an update was refused or rolled back.

The icon menu has an "Update Available" entry only while a new version is ready. It opens the Status page.

## What the status shows

`texzel-tray status` has these update fields:

| Field | Meaning |
| --- | --- |
| `version` | The version that runs now. |
| `update_available` | `true` when a newer version is ready. |
| `update_version` | The version that is ready. Empty if none. |
| `update_url` | The release notes page of that version. |
| `update_checked_at` | The time of the last good check. |
| `update_error` | Why the last check failed. Empty if it worked. |
| `update_last` | The last update result: `status`, `reason`, `version`, `at`. |
| `update_previous` | The version that `--rollback` goes back to. Empty if none. |
| `update_busy` | `true` while an update runs. |

## When the tray checks

* The running tray checks at most once a day. It asks the update servers 20 seconds after it starts, then looks again each hour. A real request goes out only when a day has passed.
* "Check Now" and `texzel-tray update` always ask.
* Each request waits 5 seconds at most.
* Any error means "nothing new". The tray shows the reason and goes on.

## The settings

Two settings in the tray's settings file control the update:

| Setting | Meaning |
| --- | --- |
| `update_mirrors` | The addresses of the update servers, in the order to try them. An empty list turns checks off, and the tray then makes no network call for updates. The default is the public texzel-updater repository on GitHub. |
| `update_channel` | `stable` (the default) or `beta`. |

When the tray is paired, the paired server is tried first, at `<server>/updates`. The server keeps a copy of the signed list for its devices. A server that has no copy yet is passed over like any server that is down.

Every server is checked the same way, so the order is only about speed. If one is down, slow, stale or wrong, the tray tries the next one. If none gives an answer it can trust, the reason that matters most is shown: a refusal of the list comes before "could not reach".

## The signed list

The tray does not read a release page. It reads a signed list of every Texzel release, in the format of The Update Framework (TUF). The tool `texzel-release` (the texzel-updates repository) writes it. The tray reads it with python-tuf, the reference client.

The list has four signed parts, each with a time limit. The tray refuses all of these:

| Fault | What the tray says |
| --- | --- |
| The list is signed by keys that the tray's root does not trust. | The update list is not signed by the keys this tray trusts. |
| The timestamp ran out (it lives 7 days). Someone is holding back a fresh list, or the server is stuck. | The signed update list has run out of time, so it may be old. |
| A list that is older than one the tray saw before. | The signed update list went back to an older version. |
| A file whose size or SHA-256 differs from the list. | The file does not match the signed list. |

The tray keeps the signed parts it last saw in `<settings folder>/cache/tuf`. That is what makes the "older than before" check possible. Deleting that folder is safe. It only resets what the tray remembers.

### What a release says about itself

Each release is a target with a path and custom fields. The tray reads these:

* The path is `tray/<channel>/texzel_tray-<version>-py3-none-any.whl`. A target of another part (the app, the server, firmware) is passed over.
* `part` must be `tray`. `channel` must match the folder and the version: a stable version has no suffix, a beta is `X.Y.Z-beta.N`.
* `stable` takes only stable versions, even when a beta number is higher. `beta` takes the highest of stable and beta. A beta comes before its own release. (`dev` builds are never offered.)
* `requires` says what the release needs: `proto` (the wire protocol) and `server_api` (for example `>=1.2`). When the tray knows what its server speaks, it does not offer a release that the server cannot talk to, and says why. Until the server reports its API version, nothing is held back.
* `notes` is the address of the release notes. `security` marks a security fix.

### The trusted root

Trust starts at one file that ships in the package, `texzel_tray/update_root.json`. The tray never takes its root from a server. A newer root is accepted only if the older root's keys signed it (2 of 3), as TUF says.

**The file in the repository is the Texzel update root.** It is root version 1 of the texzel-updater repository, made at the key ceremony of 11 December 2026 and signed by 2 of its 3 root keys. The tray moves past it through the TUF chain of newer roots, so it is only replaced in a build when a new root must be the starting point.

The variable `TEXZEL_TRAY_UPDATE_KEY` replaces the shipped root. It holds a path to a `root.json`, or its text. Tests use it. An owner who runs their own release repository with `texzel-release init` uses it too, together with `update_mirrors`.

## The checks before an install

The tray refuses the update, and changes nothing, if one of these is true:

* The file does not match the signed list (size or SHA-256), or it is over 200 MB.
* The release is no longer in the signed list.
* The wheel says it is another version than the list says.
* The wheel has no locked list of dependencies.
* The version is not newer than the one you have.
* The download fails on every server.

Each refusal gives a reason in plain words and ends with "The tray installed nothing."

### Hash locked dependencies

Every wheel carries `texzel_tray/requirements.lock`, a list of every dependency at an exact version with its hashes (`uv export --hashes`). The wheel is covered by the signed list, so the list is too. The tray installs the new version like this:

1. `uv venv` makes a new environment.
2. `uv pip install --require-hashes --no-deps -r requirements.lock` installs the dependencies. A package that has no hash, or whose file has another hash, is refused. A swapped package on the index cannot get in.
3. `uv pip install --no-deps <wheel>` installs the tray itself.

If the install fails, the new environment is deleted and the version you have is as it was. The list holds all optional parts (the `gui` and `memo` extras), so a headless install carries them too. See RELEASING.md for how the list is made. One open point is written there: until texzel-proto is public on PyPI, the list cannot carry it, and a self update in a fresh environment rolls back at the health check.

## Where things are

The install root has one folder for each version, and a pointer:

```
<root>/versions/0.1.0/        a virtual environment made with uv
<root>/versions/0.2.0-<time>/
<root>/current                a link to the active version
```

* An install made by the tray finds its own root. Any other install (for example a checkout) uses `<settings folder>/app`.
* To use the managed install, start the tray with `<root>/current/bin/texzel-tray`. Point your autostart entry at that path.
* The first update from another install records that install as the previous version. `--rollback` then points `current` at it.
* The state is in `update.json` in the settings folder: the last check, the active and the previous version, and the last result. It has no secrets.
* After a good update the tray keeps the new version and the previous one. It deletes older folders.
* The new version installs with `uv`. The tray needs `uv` on the path.
* Windows: the pointer is a symbolic link. This part is not built or tested on Windows.

## The rollback

1. The tray installs the new version in a new folder. The old folder stays as it is.
2. The tray moves `current` to the new folder.
3. It runs `texzel-tray check` from there. The check loads the settings, builds the tray without running it, and checks the version. It must finish in 30 seconds.
4. If the check fails or times out, the tray moves `current` back and deletes the new folder. The result says "rolled back" and gives the reason.
5. If the check passes, the old folder is kept as the previous version.

`texzel-tray update --rollback` runs the check on the previous version first. If that passes, it moves `current` and swaps the two versions. Run it again to go forward.

## Firmware

The tray can put a firmware update on a recorder over Bluetooth, as the phone does. The owner starts it on the server, as for the phone. The server gives the update to the relay that holds the recorder, and that relay can be the tray. The tray never starts an update by itself, and it never takes an image the server did not assign.

The tray uses the same gate as the phone (`texzel_tray/firmware_gate.py`, a port of `firmware_gate.dart`). It checks everything before it sends one byte of the image. If one check fails, the update stops, the server's record says why, and the tray does not try that image again.

| Check | What the tray refuses |
| --- | --- |
| Signed release list (first) | An image the signed Texzel release list names for another board, or at another version than the server says. A different file under a version that the list has for this board. An image the list does not name at all (an owner upload) goes on to the next check, and so does a list that can not be read right now. See "The signed release list" below. |
| Signed release manifest | No manifest, or one the owner's release key did not sign. The tray reads the key from its own pin (see below), not from the manifest. A manifest that was changed after it was signed fails here. |
| Board | A manifest for another board than the recorder reports. |
| Version, floor and rollback | An image that is not newer than the version on the recorder, or older than the lowest version the recorder takes (`fw_floor`). The server's "force" flag does not allow a step back here, as on the phone. |
| Image hash | An image whose size or SHA-256 differs from the server's list or from the signed manifest. |
| Signed `update_mode` | No signed command, one that can not be read, or one that names another image. The command must say the hash, the board, the version and the size of the image, and the board, version and size must be those of the signed manifest. It must say the target `ble`. The server's key (Ks) signed it. The tray can not check that signature, because only the recorder holds Ks. The recorder refuses a forged command at its door, before any image byte goes over. |
| Cable and cell | The cable is not in, or the cell is under 50 percent. |

### What the server sends

The tray reads only what the server really sends (`docs/sec14-server-api.md` of the Texzel server, section 5), and the phone reads the same. Each entry of the firmware list has `manifest_text`, the exact text that was signed, and `manifest_sig`, an ECDSA P-256 signature of that text in DER, base64url. The signature must be exactly the DER form: a 64 byte `r || s`, a padded integer or a byte after the end is refused. The entry also has `manifest` (the same manifest as an object, not read by the tray) and `update_mode`, an object with `name`, `ctr`, `exp` and `wire`. The tray sends `wire` to the recorder as it is. The release keys come from `GET /api/v1/release-keys` as PEM, each with its id (the SHA-256 of the key as DER), and only an ECDSA P-256 key counts. The older shapes (a manifest as a string, a 64 byte signature, a bare string for `update_mode`) are not read, because no server sends them.

### The signed release list

Before the owner manifest, the tray asks the signed Texzel release list (the list that also carries the tray's own updates). The list is read with the same TUF client and the root that ships in the package. The tray asks the owner's server first and then the update servers of the settings, the same order as the update check. It keeps its own copy of the list metadata in `cache/tuf-fw`, so a list that goes back to an older version is refused.

A firmware release in the list is `fw/<board>/<channel>/texzel-fw-<version>.bin` with custom fields that say the same part, board, channel and version. The tray hashes the image it holds and asks:

* If the list names these bytes (same SHA-256 and length), the entry must be in order, for the board of the recorder, and at the version the server says. If not, the update stops. The reasons read "The signed release list says this image is for the board clip, and this recorder is the board cv1" and "The version of the server is not the version in the signed release list".
* If the list does not name these bytes but has a release of this board at this version, the image is a different file under a released version, and the update stops: "The image is not the one in the signed release list for this version".
* If the list does not name the image, it is an owner upload. The owner manifest is then the only check of who published it, as for any upload.
* If no list can be read (no mirror answers, the list is expired, rolled back or not signed by the shipped root), the image goes on to the owner manifest in the same way. The tray logs that the list could not be read.

The recorder never reads the list. It checks the signed command by itself.

After the gate, the tray sends the signed command and waits for the recorder to say `ack`. Only then does it close its own connection to the recorder (the recorder can then be found by its update service) and upload the image with `smpclient` over Bluetooth (mcumgr, SMP). The tray runs `image test` with the hash of the image the recorder holds, then `reset`. It sends no `image confirm`: the recorder confirms the new image itself after it starts. The server learns the result from the capability record that the recorder sends when it connects again, and it calls a return to the old version a rollback.

The tray tells the server each step (fetching, installing, rebooting, failed with the reason), as the phone does.

### Progress

* The Recorders window shows a line on the recorder: "Updating to 4.1.0: sending the image, 40%. Keep the recorder close", then "the recorder restarts", then "Updated to 4.1.0". A refusal shows "Update to 4.1.0 failed: " and the reason.
* `texzel-tray firmware status` prints the same for each recorder, from the running tray. `texzel-tray status` has it in the field `firmware`.
* While an update runs, the tray leaves that recorder alone. Other recorders and the watch folders go on.

### A cut link

If the link breaks during the upload, the tray connects again (up to three times) and uploads again. The recorder answers the first request with the part of this very image it already holds, so the upload goes on from there and no byte is written twice. If the link keeps breaking, the update stops with "The link to the recorder kept breaking. The update was stopped, and the recorder is as it was". Nothing starts on the recorder until the whole image is there and `image test` has passed, so the recorder keeps the version it ran. The owner can start the update again from the server.

### The release key pin

The tray trusts one release key of the server, and it keeps it in the settings file (`release_pins`). The first time an update arrives, it takes the key the server shows as active and writes a line to the log with its fingerprint. After that it does not ask the server for the key again. If the server makes a new release key and signs an image with it, the tray refuses the image: "The release manifest is not signed by the release key this tray trusts".

To trust a new key, compare the fingerprint with the one on the server's Firmware page and run `texzel-tray firmware trust`. It shows the fingerprint and asks. To pin the key before the first update, run the same command once after the owner has made the key. Unpairing the tray forgets the pin.

### What the tests cover, and what they do not

`tests/test_firmware_relay.py` runs the tray against a simulated recorder and a fake server, with `smpclient` for real. The recorder is a small stand in (`tests/support/fakefw.py`) that answers the signed command, serves SMP over a fake Bluetooth transport, and keeps the order of events of `texzel-fw/docs/ota-ble.md`. The tests check that a good update completes, that each refusal in the table above happens before the recorder sees a command or an image byte, and that a cut upload resumes or stops cleanly.

`tests/test_firmware_server_shape.py` runs the gate on bytes that the Texzel server made with its own code (`tests/fixtures/firmware/server_firmware.json`, once for the first release key and once after the owner rotated it). `make_server_vectors.py` in the same folder writes the file. It is a pytest file that runs inside the server repository with the server's test helpers, and the command is in its first lines. The app keeps the same two files (`texzel-app/app/test/fixtures/firmware/`), and a test fails when the two copies differ, so regenerate once and copy to both. Every key is made in memory and no private key is written. `tests/test_firmware_target.py` covers the signed release list with real signed lists (`TufSite.release_fw`): another board, another version, changed bytes under a listed version, an image the list does not name, and a list that can not be read.

Nothing here has run on a board or on a radio. The board checks are in <https://github.com/Texzel/texzel-fw/blob/main/docs/ota-ble.md> ("Board checks the owner must do"). Check 2 (the upload to the second slot, `image test` with the right hash, and rc 261 with a changed hash) needs a real CV1 or Clip, now from the tray as well. Three more things only a board can show:

* that the recorder's update service stays open for its ten minutes after the tray closes its own connection, and that BlueZ, WinRT and CoreBluetooth find it by address;
* that the codes 257 to 261 reach the tray in the frame it reads (smpclient can not read them, so the tray decodes the frame);
* how long the upload takes over Bluetooth from a computer, and whether 15 seconds without an answer is a good limit.

## Tests

* `tests/test_update.py`: versions and channels, the signed list, and the refusals: a forged file, a list of other keys, a list that goes back, a frozen list, a server that is down, and an install that must stay as it was.
* `tests/test_update_upgrade.py`: a real upgrade with `uv` into a temp root and a manual rollback. It also has three failed upgrades that roll back (a crash, a failed check and a timeout), an upgrade past a dead server, and a dependency with no hash.
* `tests/test_update_surfaces.py`: the window, the menu, the status, the settings and the commands.
* `tests/test_firmware_gate.py`, `tests/test_firmware_server_shape.py`, `tests/test_firmware_target.py` and `tests/test_firmware_relay.py`: the firmware gate, the gate on the server's real shapes, the signed release list and the firmware relay, as described above.

The test repositories are real. `tests/support/tufsite.py` builds them with the release tool, a vendored copy of texzel-updates at tag v0.1.0 (`vendor/texzel-updates/VENDOR.toml`, checked by `tools/vendor_check.py`). Every key is made in memory for the test. No test reads a real key. The test wheels are real builds of this tree. They declare no dependencies, so the upgrade runs with no network.
