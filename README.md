<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/readme-header-dark.png">
    <img alt="Texzel" src="docs/brand/readme-header-light.png" width="420">
  </picture>
</p>

<h1 align="center">The tray app for Linux</h1>

<p align="center">Sends audio files, recorders and voice memos from your computer to your own Texzel server.</p>

<p align="center">
  <a href="https://texzel.com">Website</a> &nbsp;&nbsp;
  <a href="docs/using-the-tray.md">Using the tray</a> &nbsp;&nbsp;
  <a href="https://texzel.com/docs/">Docs</a>
</p>

> [!NOTE]
> There is no public release yet, and the Texzel server is not public yet either. You can read the code and run the tests today.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/tray-watch-dark.png">
    <img alt="The Watch Folders window of the tray: two folders, and the files that arrived in the first one with what happened to each" src="docs/brand/tray-watch-light.png" width="760">
  </picture>
</p>

## What it does

| | |
|---|---|
| Watch folders | Sends each new audio or video file once. It asks the server first, so a file the server already has is not sent again |
| Recorders | Carries recordings from Bluetooth recorders to your server. Tested with a simulated recorder only |
| Memos | Records a voice memo when you press a key, and again to stop |
| Meetings | Records the microphone and the computer's sound when your server asks for it. Off until you turn it on |
| Connection | HTTPS only. It sends nothing to a server whose key it does not know |
| Waiting recordings | Kept encrypted on the computer until the server has them |
| Updates | Checked against a signed list, and only when you start them. It goes back to the old version if the new one does not start |

## Run it

You need Linux, Python 3.12 and [uv](https://docs.astral.sh/uv/). From a clone of this repository:

```
uv sync --extra gui --extra memo
uv run texzel-tray run
```

Pair it with the link and code that your server shows under Devices, Relays, Add a computer. Then watch a folder:

```
uv run texzel-tray pair 'texzel://pair?s=https://texzel.example.com&c=K7M2QXRT'
uv run texzel-tray folder add ~/Recordings
```

Windows is untested and macOS is not supported.

## Tests

```
uv run pytest
```

## Documentation

| | |
|---|---|
| [Using the tray](docs/using-the-tray.md) | Commands, settings, and what happens when something fails |
| [Meetings](docs/capture-tray.md) | Record a meeting on the computer |
| [Updates](docs/update-tray.md) | How an update is checked, and firmware for recorders |
| [Hardware checks](docs/bringup-tray.md) | What a real recorder must still show |
| [Development](docs/development.md) | Tests and layout of the code |

<!-- k0:licence:start -->
## Licence

Texzel tray is free software under the **GNU AGPL-3.0-or-later** (see [LICENSE](LICENSE)). For another licence, write to licensing@texzel.com.

* Contributors sign a CLA first. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CLA.md](CLA.md).
* The name Texzel and the logo are not open licensed. See [TRADEMARKS.md](TRADEMARKS.md).
* Upstream notices are in [NOTICE](NOTICE). Third party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The full list of credits is in [CREDITS.md](CREDITS.md).

**Licence of each file (REUSE note).** Unless a file or a folder says otherwise, each file is `SPDX-License-Identifier: AGPL-3.0-or-later` and `SPDX-FileCopyrightText: 2026 Sajid Ahamed`. `vendor/` holds copies of texzel-proto and texzel-updates (`Apache-2.0`). The fonts in `texzel_tray/gui/fonts/` are `OFL-1.1`. The Texzel logo and the other brand files are not open licensed (see [TRADEMARKS.md](TRADEMARKS.md)). The licence texts are in `LICENSES/`.
<!-- k0:licence:end -->
