# texzel-updates: the release tool for Texzel

`texzel-release` builds and signs the update repository that Texzel programs check before they install an update. It is for the person who publishes releases, and for anyone who runs their own Texzel and wants their own signed feed.

Texzel has a recorder, a phone app, a desktop tray, a server and a GPU box stack. Each one used to trust whatever sat on its own release page. This tool writes one signed list of every release in the format of The Update Framework (TUF), so a client can prove that a file came from the project, that it is the newest list, and that nobody held back a fix.

## Highlights

* Four TUF roles: root (2 of 3 keys), targets, snapshot and timestamp, all Ed25519. The tests build a repository with all four and check it with `tuf.ngclient`, the reference Python client.
* Private keys are age encrypted files. They are decrypted in memory for one command and never written back in clear.
* `add` refuses a release whose file does not download yet from its public address. Files go up first, then the signed list.
* The timestamp lives 7 days. The tests show a client failing with "expired" 8 days after the last refresh, and passing at 6 days.
* A client refuses a root with one of two signatures, a targets version that went backwards, and a target file with one flipped bit.
* `revoke-list` publishes the official revocation list inside the signed list, so the nightly refresh keeps it fresh and nobody signs it again.
* `delegate-extensions` keeps the Texzel extension keys in a delegated role of the signed list, with one or two keys so a key can be rotated.
* One `bundle` command packs the metadata and the files into a tar for a machine with no network.
* The signed output is a folder of static files. Any web server, Git host or file mirror can serve it.

## Quick start

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). The package is not on PyPI yet, so install it from the release tag.

```
uv tool install "git+https://github.com/Texzel/texzel-updates@v0.2.0"
```

The commands below make a throwaway repository in a scratch folder. Every key in it is for the demo. The passphrase comes from an environment variable here so the example runs without prompts. Normally you type it.

```
export TEXZEL_UPDATES_PASSPHRASE="throwaway demo passphrase"
mkdir -p demo/keys && cd demo
texzel-release keygen keys/root-a keys/root-b keys/root-c keys/targets keys/online
```

```
keys/root-a.key.age  key id 07d44f600da4a7cba0e17eeef845fff8713f14bed79d641432f7280d295cd985
keys/root-b.key.age  key id 4c34386cc7215692febaf94aa03ef436215eb328522b0304645d434413332595
keys/root-c.key.age  key id 68a3c4ab89bbba74957ee0e1eb3333ac4c6ee7424393c6a2670d8aac3249c010
keys/targets.key.age  key id c128e2870a226809964f4334ff229f108e2206c23f7e6c1d35a579c4724a4b9f
keys/online.key.age  key id 07daab88755f4abf4dd349b9e108a6bef5a420b36e3f49fbead85fc2c00cbe99
```

Make the repository. Only one root key signs here, so the root waits for a second signature.

```
texzel-release init --repo repo \
  --root-pub keys/root-a.pub.json --root-pub keys/root-b.pub.json --root-pub keys/root-c.pub.json \
  --targets-pub keys/targets.pub.json --online-pub keys/online.pub.json \
  --key keys/root-a.key.age --key keys/targets.key.age --key keys/online.key.age
```

```
created repo: targets, snapshot and timestamp are signed.
root version 1 has 1 of 2 signatures and waits in pending/root.json. Run sign with another root key.
```

```
texzel-release sign --repo repo --key keys/root-b.key.age
```

```
root version 1 is signed by enough keys and is live.
```

Release a file. `stage` copies it into `repo/targets/` under its hash name. Serve that folder, then `add` fetches the file back and refuses if it is not there.

```
echo "firmware image" > texzel-fw-4.1.0.bin
texzel-release stage --repo repo --part fw --board cv1 --version 4.1.0 --channel stable \
  --commit 0123456789abcdef0123456789abcdef01234567 --security --floor 4.1.0 \
  --requires proto=1 --requires 'server_api=>=1.2' texzel-fw-4.1.0.bin
python3 -m http.server 8765 -d repo &
```

```
repo/targets/fw/cv1/stable/c39ec4dbbcf8c1898f0ed7bb51117f5e71ae4531cabe86156e7d7f2a01c394e8.texzel-fw-4.1.0.bin
```

Run `add` with the same options as `stage`, plus where `targets/` is served and the targets key. The first run points at a port with no server, to show the refusal.

```
texzel-release add --repo repo --target-base-url http://127.0.0.1:9/targets --key keys/targets.key.age \
  --part fw --board cv1 --version 4.1.0 --channel stable --commit 0123456789abcdef0123456789abcdef01234567 \
  --security --floor 4.1.0 --requires proto=1 --requires 'server_api=>=1.2' texzel-fw-4.1.0.bin
```

```
error: http://127.0.0.1:9/targets/fw/cv1/stable/c39ec4db...texzel-fw-4.1.0.bin does not download yet (<urlopen error [Errno 111] Connection refused>). Upload the file first, then run add again.
```

With the right address it lists the release. Then `refresh` signs the snapshot and the timestamp, and `verify` checks the whole folder like a client.

```
texzel-release add --repo repo --target-base-url http://127.0.0.1:8765/targets --key keys/targets.key.age \
  --part fw --board cv1 --version 4.1.0 --channel stable --commit 0123456789abcdef0123456789abcdef01234567 \
  --security --floor 4.1.0 --requires proto=1 --requires 'server_api=>=1.2' texzel-fw-4.1.0.bin
texzel-release refresh --repo repo --key keys/online.key.age
texzel-release verify --repo repo
texzel-release status --repo repo
```

```
checked http://127.0.0.1:8765/targets/fw/cv1/stable/c39ec4db...texzel-fw-4.1.0.bin: it downloads and matches. Release added to targets.json. Run refresh next.
snapshot version 2 and timestamp version 2 signed.
verified: root version 1, 1 targets download and match.
root       version 1    expires 2027-12-10T22:46:09+00:00  365.0 days left
targets    version 2    expires 2027-03-10T22:46:20+00:00  90.0 days left
snapshot   version 2    expires 2027-01-09T22:46:23+00:00  30.0 days left
timestamp  version 2    expires 2026-12-17T22:46:23+00:00  7.0 days left
  fw/cv1/stable/texzel-fw-4.1.0.bin  4.1.0 (stable)
```

Last, the offline bundle. Stop the demo server with `kill %1`.

```
texzel-release bundle --repo repo texzel-updates.tar
```

```
wrote texzel-updates.tar with 7 files.
```

## How it works

TUF splits trust into roles that use different keys, so one stolen key cannot ship a bad update. Texzel uses the four standard roles.

| Role | What it signs | Key | Expires |
|---|---|---|---|
| root | which keys hold each role | 3 keys, 2 must sign, offline | 365 days |
| targets | every release: path, hash, size and the Texzel fields | 1 key plus a spare, offline | 90 days |
| snapshot | which version of targets is current | online key | 30 days |
| timestamp | which snapshot is current, re-signed daily | the same online key | 7 days |

A client holds a copy of `root.json` that shipped with it. It follows later root versions by itself, then reads the timestamp, the snapshot and the targets, and downloads a file only if the hash and size match. Version numbers stop a rollback to an older signed list. The short timestamp expiry stops a freeze, where a mirror keeps showing an old list so a client never learns of a fix.

```mermaid
flowchart LR
    S[stage: copy file to targets/] --> U[upload the output folder]
    U --> A[add: file must download, then sign targets.json]
    A --> R[refresh: sign snapshot and timestamp]
    R --> P[publish the folder to the mirrors]
    P --> C[clients check with TUF]
```

The files go up first, and the signed list that names them goes up last. So clients never see a release that they cannot download.

### The output folder

The tool writes the repository into a folder of its own, `repo/` by default. That folder is what you publish. It is not part of this tool's Git history, because the timestamp changes every day and would bury the code history under daily commits. Make the output folder a separate Git repository, or a web root, and publish from there.

```
repo/metadata/1.root.json  N.targets.json  N.snapshot.json  timestamp.json
repo/targets/<dir>/<sha256>.<file name>
repo/pending/root.json        a root that still waits for signatures; do not publish this
```

Targets are stored under their hash (consistent snapshots), so an old and a new release can sit side by side on a mirror. Serve `repo/metadata/` and `repo/targets/` under one base address.

## Usage

Every command takes `--config`, `--repo`, `--passphrase-file` and `--now`. `--now` signs as if it were another UTC time, like `2026-12-01T00:00:00`. The tests use it to move the clock. Do not use it on a real repository.

| Command | What it does |
|---|---|
| `keygen NAME...` | Makes an Ed25519 key. Writes `NAME.key.age` (encrypted) and `NAME.pub.json` (public). Refuses to overwrite a key. |
| `init` | Creates the repository: root, targets, snapshot, timestamp. A root with too few signatures waits in `pending/`. |
| `sign --key K` | Adds a root signature to the pending root. It goes live when both thresholds are met. |
| `stage FILE` | Copies a release file into `targets/` under its hash name. |
| `add FILE` | Lists a release in `targets.json` after the file downloads from its public address and matches. |
| `renew --role root\|targets` | New version and expiry, same keys. Targets expire after 90 days, root after a year. |
| `rotate --role R --add PUB --remove KEYID` | A new root that swaps a key of a role. Needs 2 root signatures. |
| `delegate-extensions` | Sets the Texzel extension keys (the `extensions-verified` role) in `targets.json` from minisign public key files. See "Extension keys". |
| `revoke-list` | Publishes the revocation list as `ext/revoked.yaml` of the `extensions-verified` role. See "The revocation list". |
| `refresh` | Signs snapshot and timestamp with the online key. Refuses if targets have expired. |
| `bundle OUT.tar` | Verifies the folder, then packs the metadata and every listed file. Refuses stale metadata. |
| `verify` | Checks the folder (or `--url`) with `tuf.ngclient`, downloading every target. |
| `status [--json]` | Versions, days left, pending root and the listed releases. |

Exit code 0 means done. Exit code 1 prints `error:` and a reason on stderr.

### The Texzel fields of a target

`add` and `stage` take these fields and write them under `custom.texzel` in `targets.json`.

| Option | Rule |
|---|---|
| `--part` | `fw`, `app`, `tray`, `server`, `ms` or `lib`. Decides the folder: `fw/<board>/<channel>/`, `<part>/<channel>/` or `lib/<name>/`. |
| `--version`, `--channel` | `stable` has no suffix, `beta` needs `-beta.N`, `dev` needs `-dev.N`. The file name must contain the version. |
| `--board`, `--name` | The board of a `fw` target. The library name of a `lib` target. |
| `--security`, `--floor` | A security release needs a floor, the lowest firmware version a recorder may keep. |
| `--requires K=V` | `proto=1`, `server_api=>=1.2`, `relay_app=>=0.3.0`. |
| `--commit` | The git commit of the release tag, in lower case hex. |
| `--released`, `--notes` | The date (default today) and the release notes address. |

A release never changes. Adding the same path with other content, or the same part, board, channel and version under another path, is refused. Publish a new version instead.

## Extension keys

A Texzel server checks Verified extensions and `revoked.yaml` against minisign keys (minisign is a small tool that signs files). The signed list carries those keys, so a key can change without a new server release. They sit in `targets.json` as one delegated role, `extensions-verified` (threshold 1, paths `ext/*`). Each key is an Ed25519 TUF key with an extra `minisign_id` field: the minisign key id, 16 hex characters, as `texzel ext keygen` prints it. texzel-ext (`tufkeys.keys_from_targets` and `fetch_keys`) reads the role back into minisign public key lines.

`delegate-extensions` changes the role and signs `targets.json` with the targets key. It reads the minisign public key files (`.pub`) that `texzel ext keygen` writes, and never touches a secret minisign key.

| Option | Meaning |
|---|---|
| `--add PUB` | Lists the key in this minisign public key file. Repeat for two keys. |
| `--remove KEYID` | Takes out the key with this minisign key id. Repeat to remove more. |
| `--replace` | Lists only the `--add` keys and drops the others. |
| `--key K` | The targets key file. |

The role always holds one or two keys. The command refuses a change that would leave it empty or give it three, and it refuses a key id that is already listed with another key. A change that leaves the role as it is writes nothing and does not raise the version. Like `add`, it stops after `targets.json` and asks for `refresh`, so the publish order is the same: upload, then sign targets, then refresh, then publish.

Rotate a key in three signed versions, with `refresh` and a publish after each:

```
texzel-release delegate-extensions --key keys/targets.key.age --add old.pub
texzel-release delegate-extensions --key keys/targets.key.age --add new.pub
texzel-release delegate-extensions --key keys/targets.key.age --remove 4F2A9C07B13D58E6
```

The first line starts the role, the second lists both keys so that either one verifies, and the third drops the old one once the new key signs everything. `status` shows the listed key ids. `renew --role targets` keeps the role. A targets key that is lost is replaced through `rotate` and root, and `renew --role targets` with the new targets key signs the role again.

## The revocation list

The official list of revoked extension versions travels inside this signed list, as the target `ext/revoked.yaml` of the delegated role `extensions-verified`. The role's keys are the Texzel extension keys (see "Extension keys").

* Nobody and no extra job signs the list again to keep it fresh. The role metadata lists the file's hash. The snapshot lists the role metadata, and the nightly `refresh` (the online key) signs a new snapshot and timestamp. A client that checks the chain with `tuf.ngclient` refuses a frozen or replayed list. texzel-ext reads it with `tufkeys.fetch_revoked`: a chain that is expired or replayed gives a "could not confirm the latest list" status, never a stop of installed extensions.
* Changing the list (adding a revocation) needs the Texzel extension key, because the role metadata is signed with it. The online key cannot do that.

```
texzel-release revoke-list --file revoked.yaml --key keys/texzel-ext.key
texzel-release refresh --key keys/online.key.age
```

| Option | Meaning |
|---|---|
| `--file F` | The list. It has `version` (a whole number, higher than the published one), `revoked` (entries with `id` and a 64 character `sha256`), and optionally `signed` and `expires`. texzel-ext writes it with `index.new_revoked(entries, version=, now=, days=None)`. |
| `--key K` | The Texzel extension key: the minisign secret key file that `texzel ext keygen` writes (its passphrase comes from the same places as every key passphrase), or an age encrypted TUF key ending in `.key.age`. It must be a key of the role. |
| `--role-days N` | How long the role metadata is valid (default 730). This is not the list's freshness, which the timestamp gives, but a client refuses a role that ran out, so renew it with `revoke-list` before then. |

* `expires` is optional in the list here. When it is there it must be in the future and at most 90 days after `signed` (or now). A list that texzel-ext would refuse is refused before it is signed.
* The same text again changes nothing. A list with a `version` that is not higher than the published one is refused, so the list never goes back.
* The file is written to `targets/ext/<sha256>.revoked.yaml`. Upload it before the metadata, as for a release.
* After a key rotation (`delegate-extensions --remove`), the role metadata is signed by a key that is gone. `refresh` still lists the role (a client refuses a snapshot that drops a role) and prints a warning. Run `revoke-list` again with the new key and a higher `version`.
* `verify` and `bundle` include `ext/revoked.yaml`. `status` shows the role's expiry and the list version.

## Keys

Every key is Ed25519. A private key is an [age](https://age-encryption.org) file locked with a passphrase, written by `keygen` through pyrage. The standard `age --decrypt` tool opens the same file, so you can reach a key without this tool. The public half sits beside it in `.pub.json`, and its key id is the fingerprint to record.

The passphrase comes from the first of these:

1. `--passphrase-file` or `TEXZEL_UPDATES_PASSPHRASE_FILE`, a file such as a systemd credential.
2. The `TEXZEL_UPDATES_PASSPHRASE` environment variable.
3. A prompt, once for each key file.

Opening a key takes about a second, because age uses a deliberately slow key derivation. `docs/key-ceremony.md` lists the steps to make the keys, store them and test the copies.

## Configuration

Settings come from a TOML file, then environment variables, then flags. A flag wins.

| Setting | TOML key | Environment | Default |
|---|---|---|---|
| Output folder | `repo` | `TEXZEL_UPDATES_REPO` | `repo` |
| Where `targets/` is served | `target_base_url` | `TEXZEL_UPDATES_TARGET_BASE_URL` | none |
| Passphrase file | `passphrase_file` | `TEXZEL_UPDATES_PASSPHRASE_FILE` | none |
| Days each role stays valid | `[expiry_days]` `root`, `targets`, `snapshot`, `timestamp` | none | 365, 90, 30, 7 |
| Settings file | none | `TEXZEL_UPDATES_CONFIG` | none |

```toml
repo = "~/texzel-releases"
target_base_url = "https://updates.example.com/targets"

[expiry_days]
timestamp = 7
```

## Daily refresh on a server

The timestamp lives 7 days, so a machine that is always on must sign it again every day. Only the online key lives there, and that key cannot add a release. It can only re-sign the snapshot and the timestamp. A thief who takes it can hold clients on an older list until `targets.json` expires (90 days), and root can replace the key before that.

The unit files are in `deploy/`. Nothing here is installed by the tool. To install them, as the user that will own the key:

```
mkdir -p ~/.config/systemd/user ~/.config/texzel-updates
cp deploy/texzel-updates-refresh.service deploy/texzel-updates-refresh.timer ~/.config/systemd/user/
cp online.key.age ~/.config/texzel-updates/
printf '%s' 'THE PASSPHRASE' > ~/.config/texzel-updates/online.passphrase
chmod 600 ~/.config/texzel-updates/online.passphrase
```

Write `~/.config/texzel-updates/config.toml` with `repo` set to the output folder, a clone of the published repository. Install the tool for that user with `uv tool install`. Then:

```
systemctl --user daemon-reload
systemctl --user enable --now texzel-updates-refresh.timer
loginctl enable-linger "$USER"
systemctl --user list-timers texzel-updates-refresh.timer
```

The passphrase file is a plain file on that machine. Anyone who can read it can use the online key, but cannot add a release. Keep the file mode at 600. `systemd-creds encrypt` can seal it to the machine, with `LoadCredentialEncrypted` in the unit instead of `LoadCredential`.

The service only refreshes. To publish, add an `ExecStartPost` script that commits `metadata/` and pushes it to the mirrors. The unit has a commented line for it. Before each run, pull the folder, so it signs over the newest `targets.json` from the release machine.

If the timer fails, `systemctl --user status texzel-updates-refresh.service` shows the error. The most common one is expired targets. Run `renew --role targets` on the release machine.

## Behaviour on failure and limits

* A command that cannot finish prints `error:` and exits with code 1. A failed `init` can leave files behind. Delete the output folder and run it again.
* `add` fails if the address is unreachable, returns an error, or serves other bytes than the file you give.
* `refresh` fails if `targets.json` has expired or is not signed by a key that root trusts.
* `bundle` fails if the metadata has expired, a listed file is missing from `targets/`, or the folder does not verify.
* A root version waits in `pending/` until both its own keys and the keys of the root before it have signed enough. A key that is not a root key is refused.
* The only delegated role is `extensions-verified`. It holds the Texzel extension keys and, once `revoke-list` ran, one target: `ext/revoked.yaml`.
* The tool does not publish. It does not upload files, push to a Git host or send anything over the network except the check in `add`.
* The tool does not install anything on a client. The server, the app, the tray and the speech stack each check the repository in their own code.

## Performance

With Python 3.13 on a laptop, the tests run in about 30 seconds. Most of that time goes to age, which needs 1 to 1.5 seconds to make or open one key file. Signing and verifying a small repository take well under a second.

## Where it fits in Texzel

Texzel is a recorder, an app, a tray program, a server and a speech stack on a GPU machine. This tool is the publisher's side of its update system. It also works alone, because the output folder is a plain TUF repository and any TUF client reads it.

| Repository | What it does here |
|---|---|
| texzel-updates (this one) | Makes and signs the repository |
| [texzel-updater](https://github.com/Texzel/texzel-updater) | The signed repository that this tool writes for Texzel itself |
| [texzel-ext](https://github.com/Texzel/texzel-ext) | The extension SDK. Reads the extension keys and the revocation list from it |
| [texzel](https://github.com/Texzel/texzel) (server) | Mirrors it and installs server updates after checking it (coming soon) |
| [texzel-tray](https://github.com/Texzel/texzel-tray), [texzel-app](https://github.com/Texzel/texzel-app) | Check releases against it (coming soon) |
| [texzel-ms](https://github.com/Texzel/texzel-ms) | The speech stack. Its `stack update` will check the signed commit (coming soon) |

## Development

```
uv run pytest -q
bash tools/ci.sh
```

The tests of `delegate-extensions` and `revoke-list` read the result back with texzel-ext's `tufkeys` module. They look for the sibling checkout `../texzel-ext/src` (or the folder in `TEXZEL_EXT_SRC`) and skip those tests when it is not there (in CI they fail instead). They load only `tufkeys` (and its `signing` and `revokedlist` modules), so texzel-ext and its other dependencies are not installed. The one extra development dependency is `httpx`, which `tufkeys` imports. The revoke-list tests make their extension key with texzel-ext's `keygen` in a temporary folder.

`tools/ci.sh` runs the tests, the scrub check, a build of the wheel, a clean install and a start of the command line. The scrub check fails on secrets, home paths, private host names and personal data in tracked files. All keys in the tests are made in memory for the test and are thrown away.

## Versioning, licence, credits, contributing

Versions follow SemVer and the `v*` tag. A change to the folder layout or to the custom fields is breaking, because every client reads them. See `CHANGELOG.md`.

Apache License 2.0. See `LICENSE`, `NOTICE` and `CREDITS.md`. Built on python-tuf, securesystemslib and pyrage. The name Texzel and its logo are not open licensed (see `TRADEMARKS.md`).

Contributions are welcome. Read `CONTRIBUTING.md` first. Each contributor signs `CLA.md` once.
