# Record meetings with the tray

The tray can record a meeting when the server asks it to. The server owns the meeting. The tray is one capture source. The protocol is in the server's `docs/capture.md`.

## Turn it on

Capture is off until you turn it on. When it is off, the server cannot ask this computer to record.

```
texzel-tray capture on           keep capture on (restart the tray to apply it)
texzel-tray capture off          turn it off
texzel-tray capture status       say if it is on, and what the running tray does
texzel-tray run --capture        turn it on for this run only
texzel-tray run --headless --capture
```

The tray needs the PipeWire tools on Linux: `pactl` and `pw-record`. It also needs the memo extra (`uv sync --extra memo`), which holds the Opus encoder.

## What the tray offers

The tray tells the server what it can record. The list follows your devices. When you plug in a microphone or take one out, the list changes within a second.

| Input | What it is |
| --- | --- |
| `mic:default` | The default microphone. It follows the system when you pick another default. |
| `mic:<name>` | One microphone, for example a USB or Bluetooth headset. It stays chosen until you unplug it. |
| `system` | The computer sound: everything that plays on the output device in use, from every app. |

The server shows these in the picker of the web page. Each input you tick becomes its own track.

## What happens in a meeting

1. The server sends a `start` command. The tray shows the reminder text of the server as a notification (and writes it in the log). Tell the people in the meeting.
2. The tray records each track as one mono track. Each track is cut into pieces of about 30 seconds. Each piece is stored on disk, sealed with the key of the keyring, and sent to the server as the recording named in the command.
3. The tray tells the server how it does, every 5 seconds, with the level of each track.
4. The server sends `stop` (or the longest meeting time ends). The tray cuts the last piece and closes each recording.

The tray drops a `start` that is older than 60 seconds. A `start` that arrives twice does nothing the second time.

### When the sound system changes

* The computer sound follows the output device. When you change from speakers to a headset, the tray records from the new output within 2 seconds. The recording is the same recording. The short gap is filled with silence, so the track keeps its place in time.
* A microphone that you chose stays chosen. If you unplug it, the tray uses the default microphone and tells the server in plain words.
* If an input gives only silence for 10 seconds, the tray reports it as failed, with the reason, and records on. It reports `capturing` again when sound returns.

### When the server is not there

The recording does not stop. The pieces wait on disk. The tray sends them when the server comes back, and closes each recording. If you stop the tray while a meeting records, the next start of the tray closes those recordings with the pieces it has.

## The meeting app hint

When another app opens a microphone, the tray tells the server (`capture/hint`). The server decides what to do. By default it does nothing. The owner can turn on Auto start in the meeting rules.

The tray does not hint for its own streams, for a stream with `media.role=production`, for a stream with `stream.capture.sink`, for a paused stream, or for an app that records the sound of an output.

## Windows

The Windows code is built, and it is tested only against a fake `pyaudiowpatch`. **It has not been tested on a real Windows computer.** The tray writes this in its log when it starts the Windows backend. It uses WASAPI loopback for the computer sound and the normal capture for each microphone, and it looks at the default output every 2 seconds. It has no meeting app hint yet. Install `PyAudioWPatch` to use it.

## For developers

| File | Job |
| --- | --- |
| `texzel_tray/capture/messages.py` | The four messages. They read and write the fixtures byte for byte. |
| `texzel_tray/capture/inputs.py` | The list of inputs, and the call that sends it. |
| `texzel_tray/capture/stream.py` | The command stream (server sent events), with the reconnect rules. |
| `texzel_tray/capture/recorder.py` | The tracks, the pieces and the follow of the sound system. |
| `texzel_tray/capture/queue.py` | The sealed pieces and their upload. |
| `texzel_tray/capture/state.py` | The state and the level of each track. |
| `texzel_tray/capture/hint.py` | The meeting app hint. |
| `texzel_tray/capture/linux.py`, `pactl.py` | PipeWire: `pw-record` and `pactl`. |
| `texzel_tray/capture/windows.py` | WASAPI through PyAudioWPatch. Not tested on Windows. |

The tests use a fake sound system and never touch a microphone. `tests/test_capture_pipewire.py` uses a real PipeWire with two virtual devices that it loads and removes. It skips when the tools are missing. The end to end test (`pytest -m e2e tests/e2e/test_capture_e2e.py`) needs a server checkout that has the capture routes. Set `TEXZEL_CAPTURE_SERVER_DIR` and `TEXZEL_CAPTURE_SERVER_PYTHON` if yours is not in the default place.

The fixtures in `tests/fixtures/capture` come from texzel-proto (the vendored tag). Refresh them with `tools/sync-capture-fixtures.sh`.
