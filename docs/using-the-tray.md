# Using the tray

This page shows how to pair the tray, how to use each part of it, and what it does when something goes wrong.

## Pair with your server

On your server, open Devices, then Relays, then Add a computer. The server shows a link and a code. The code works one time and ends after 10 minutes.

Pair with the link:

```
uv run texzel-tray pair 'texzel://pair?s=https://texzel.example.com&c=K7M2QXRT'
```

Or type the address and the code. You can give the computer a name:

```
uv run texzel-tray pair https://texzel.example.com K7M2-QXRT --name Laptop
```

To forget the server and the sign in of this computer, run `uv run texzel-tray unpair`.

## Watch folders

Add a folder:

```
uv run texzel-tray folder add ~/Recordings
```

With `--move`, the tray moves each file to an `imported/` folder inside the watched folder after the server has it.

The tray reads wav, mp3, m4a, aac, ogg, opus, flac, webm, amr, 3gp, mp4, mov, mkv and m4v files. For a video file, the server takes the audio.

The tray takes a file when its size and its change time have not moved for 10 seconds. It never deletes the original. It makes a hash of the file and asks the server first, so a file the server already has is not sent again.

Save an audio file in the folder. The Watch Folders window shows it as imported, and the recording appears on your server. Other commands:

* `texzel-tray folder list` shows the watched folders.
* `texzel-tray folder remove ID` stops watching one.
* `texzel-tray scan` looks at the folders now.

## Recorders

Open Recorders in the window and choose Pair Recorder. Recorders need Bluetooth with BlueZ. Without Bluetooth, the folders keep working.

A recorder talks to one program at a time. The server keeps an order of programs for each recorder. A program that ranks higher takes the recorder over after it hears it at minus 75 dBm or stronger for 10 seconds.

The tray lets a recorder delete a recording only after the server holds it complete. An upload that stops goes on where it stopped.

A recorder that runs the stock Omi firmware gets basic switching only.

## Memo

Bind the command `texzel-tray memo` to a key in the shortcut settings of your desktop. The first press starts a memo. The second press stops it and sends it. A command works on Wayland, where an app cannot own a global shortcut. The memo is 16 kHz mono Opus.

## Meetings

Meeting recording is off. To turn it on, run this and start the tray again:

```
uv run texzel-tray capture on
```

Then the server can ask this computer to record the microphone and the computer sound. Each one is a mono track. It needs the PipeWire tools `pactl` and `pw-record`. The tray shows a notice when a meeting recording starts. Tell the people in the room before you record.

Turn it off with `capture off`. `capture status` shows the state. [Record meetings with the tray](capture-tray.md) has the details.

## Updates

The tray never updates itself. You start each update:

```
uv run texzel-tray update
```

* `update --check` only looks for a new version.
* `update --rollback` goes back to the old version.

The tray reads a signed list of releases and checks every file against it. If the new version does not start, the tray goes back to the old one. [Update the tray](update-tray.md) explains the checks.

## Commands

| Command | What it does |
|---|---|
| `texzel-tray run` | Runs the tray. `--headless` runs it with no window and no icon. |
| `texzel-tray pair` | Pairs with a server, from a link or from an address and a code. |
| `texzel-tray unpair` | Forgets the server and the sign in of this computer. |
| `texzel-tray status` | Shows what the running tray is doing. |
| `texzel-tray folder add`, `list`, `remove` | Manages the watch folders. |
| `texzel-tray scan` | Scans the watch folders now. |
| `texzel-tray memo` | Starts or stops a memo on the running tray. |
| `texzel-tray capture on`, `off`, `status` | Controls meeting recording. |
| `texzel-tray update` | Looks for a new version and installs it after the checks. |
| `texzel-tray firmware status`, `trust` | Shows the firmware updates that the tray carries to recorders, and trusts the release key that the server shows. |
| `texzel-tray check` | Tests that the tray starts, without running it. |

Without the extra packages `gui` and `memo`, use `run --headless`.

## Settings

The settings live in one file in the settings folder of your system. On Linux this is `~/.config/texzel-tray`. Only you can read it.

| Setting | Meaning |
|---|---|
| `--home` or `TEXZEL_TRAY_HOME` | Moves the settings folder. |
| `TEXZEL_ALLOW_LOOPBACK_HTTP=1` | Allows plain `http://` to `127.0.0.1` and `localhost`, for development. It is off by default. |

The token of this computer is in the system keyring (Secret Service or KWallet). Recordings that wait to be sent are encrypted with AES-256-GCM, with a key from the same keyring. Without a keyring, the token stays in the settings file and the Status window says so.

## When something fails

* If the server is not reachable, recordings and memos stay on the computer. The tray tries again after 2, 5, 10 and 30 seconds, then every 60 seconds.
* If the server key matches neither key in the pairing link, the tray sends nothing and says "This server's certificate changed. Pair again."
* An upload goes in pieces. The tray writes down the pieces of a recording before it sends the first one, and it asks the server which pieces it holds. An upload that stops goes on where it stopped.

## Limits

* The tray talks only to your server and to the update list. The update list is public and carries no recordings.
* The tray accepts `https://` addresses only.
* The recorder code has only run against a simulated recorder and a fake radio. [Hardware checks](bringup-tray.md) lists what a real recorder must still show.
* Linux works. Windows is not tested on a real computer. macOS is not supported.
