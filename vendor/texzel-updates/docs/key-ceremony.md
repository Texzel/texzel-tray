# Key ceremony

These are the steps for making the real keys of an update repository. The keys are age encrypted files, and only you know the passphrases. The tool makes the keys. It does not decide where they are stored.

## Before you start

1. Use a machine you trust, with no screen sharing. A live USB system with no network is best.
2. Install `texzel-release` there. Check that `age --version` also works if you want a second way to open the files.
3. Pick the passphrases. Use a different one for each key group (root, targets, online) so the machine that signs daily never holds one that opens a root key. Write them on paper and keep the paper in a second place.

## Make the keys

```
mkdir keys && cd keys
texzel-release keygen root-a root-b root-c targets targets-spare online
```

Each command asks for a passphrase once per key. The files are `NAME.key.age` (encrypted, mode 600) and `NAME.pub.json` (public).

## Make the repository

```
texzel-release init --repo repo \
  --root-pub root-a.pub.json --root-pub root-b.pub.json --root-pub root-c.pub.json \
  --targets-pub targets.pub.json --targets-pub targets-spare.pub.json \
  --online-pub online.pub.json \
  --key root-a.key.age --key root-b.key.age --key targets.key.age --key online.key.age
```

`init` needs the online key only to sign the first timestamp. It reports `root version 1 is signed by enough keys and is live.` when 2 root keys signed. With fewer, it leaves the root in `pending/`.

## Store and test

1. Keep the `*.key.age` files of root-a, root-b, root-c and targets-spare in storage that only you can reach, in a folder per key group. Never store a passphrase next to them.
2. Copy the same files to a USB stick that stays away from the main machine.
3. Copy only `online.key.age` and its passphrase to the machine that signs daily (see the README, "Daily refresh on a server").
4. Write each `key id` into `keys.md` of the published repository and in a second safe place. These are public.
5. Test the backup the same day. On a clean machine, restore each key from the stored copy and run a signing step with it: `texzel-release renew --role targets` for the targets key, `texzel-release sign` or `renew --role root` for a root key, `refresh` for the online key. Then run `texzel-release verify`.
6. Repeat the test once a year, at the root renewal (`renew --role root`, 2 root keys), and whenever you move a backup.

## The check that proves it

Restore every key on a clean machine, sign a test file with it and verify the result. Record the date in `keys.md`.

## Lost or stolen keys

A lost or stolen targets key or online key is replaced with `rotate` (2 root signatures), then the targets are signed again. One lost root key is replaced the same way. Two lost root keys cannot be repaired: every client needs a new build with a new `root.json`.
