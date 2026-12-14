"""The Windows capture code (UNVERIFIED on a real Windows computer: no Windows is available to the project). These tests run it against a fake PyAudioWPatch, on any
system, and check that nothing of it is loaded where it does not belong."""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from texzel_tray.capture import select_backend
from texzel_tray.capture.backend import CaptureUnavailable, Resolved
from texzel_tray.capture.windows import UNVERIFIED_NOTE, WindowsBackend, load_pyaudiowpatch, to_mono_16k
from tests.support.capturefakes import START_S, FakeClock, dominant_hz, tone, until

run = asyncio.run


class FakeStream:
    def __init__(self, callback):
        self.callback, self.stopped, self.closed = callback, False, False

    def stop_stream(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeModule:
    """A stand-in for `pyaudiowpatch`: the devices of a Windows computer, in memory."""

    paWASAPI, paInt16, paContinue = 13, 8, 0

    def __init__(self):
        self.devices = [
            {"index": 0, "name": "Speakers (Realtek)", "maxInputChannels": 0, "defaultSampleRate": 48000.0},
            {"index": 1, "name": "Microphone (Realtek)", "maxInputChannels": 2, "defaultSampleRate": 48000.0},
            {"index": 2, "name": "Headset Microphone (USB)", "maxInputChannels": 1, "defaultSampleRate": 44100.0},
            {"index": 3, "name": "Speakers (Realtek) [Loopback]", "maxInputChannels": 2, "defaultSampleRate": 48000.0, "isLoopbackDevice": True},
            {"index": 4, "name": "Headset (USB) [Loopback]", "maxInputChannels": 2, "defaultSampleRate": 48000.0, "isLoopbackDevice": True},
        ]
        self.default_in, self.default_loopback = 1, 3
        self.streams: list[FakeStream] = []
        module = self

        class PyAudio:
            def get_host_api_info_by_type(self, kind):
                assert kind == module.paWASAPI
                return {"index": 7, "defaultInputDevice": module.default_in}

            def get_device_info_generator_by_host_api(self, host_api_index):
                assert host_api_index == 7
                return iter([dict(d) for d in module.devices])

            def get_device_info_by_index(self, i):
                return dict(module.devices[i])

            def get_default_wasapi_loopback(self):
                return dict(module.devices[module.default_loopback])

            def open(self, **kw):
                s = FakeStream(kw["stream_callback"])
                s.kw = kw
                module.streams.append(s)
                return s

            def terminate(self):
                pass

        self.PyAudio = PyAudio


def test_nothing_of_the_windows_code_is_loaded_on_linux_unless_it_is_asked_for():
    out = subprocess.run([sys.executable, "-c", "import sys, texzel_tray.capture as c; c.select_backend('linux'); "
                          "print('texzel_tray.capture.windows' in sys.modules, 'pyaudiowpatch' in sys.modules)"], capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["False", "False"], out.stderr


def test_a_system_with_no_capture_support_says_so_in_plain_words():
    with pytest.raises(CaptureUnavailable, match="not supported"):
        select_backend("freebsd14")


def test_without_pyaudiowpatch_the_windows_backend_refuses_cleanly_instead_of_crashing():
    try:
        import pyaudiowpatch  # noqa: F401
    except ImportError:
        with pytest.raises(CaptureUnavailable, match="PyAudioWPatch"):
            load_pyaudiowpatch()
        with pytest.raises(CaptureUnavailable):
            select_backend("win32")
    else:
        pytest.skip("PyAudioWPatch is installed here")


@pytest.mark.skipif(sys.platform != "win32", reason="the real PyAudioWPatch exists on Windows only")
def test_the_real_pyaudiowpatch_loads_on_windows():  # pragma: no cover - never runs on Linux
    assert load_pyaudiowpatch().PyAudio


def test_the_backend_says_in_its_log_and_its_flag_that_it_is_unverified(caplog):
    with caplog.at_level("WARNING", logger="texzel_tray"):
        b = select_backend("win32", module=FakeModule())
    assert b.unverified and b.name == "wasapi" and UNVERIFIED_NOTE in caplog.text
    assert "not tested on a real Windows computer" in (sys.modules["texzel_tray.capture.windows"].__doc__ or "") or "UNVERIFIED" in sys.modules["texzel_tray.capture.windows"].__doc__


def test_the_inputs_are_the_default_microphone_each_microphone_and_the_computer_sound():
    inputs = run(WindowsBackend(FakeModule()).inputs())
    assert [(i.id, i.kind, i.present) for i in inputs] == [("mic:default", "mic", True), ("mic:Headset Microphone (USB)", "mic", True),
                                                          ("mic:Microphone (Realtek)", "mic", True), ("system", "system", True)]


def test_the_computer_sound_opens_the_loopback_of_the_output_in_use_and_gives_16k_mono():
    m = FakeModule()
    b = WindowsBackend(m)

    async def go():
        r = await b.resolve("system", "system")
        assert r == Resolved("system", "3", sink=True)
        s = await b.open(r)
        kw = m.streams[0].kw
        assert kw["input"] and kw["input_device_index"] == 3 and kw["channels"] == 2 and kw["rate"] == 48000
        stereo = bytearray()
        one = tone(1, 880)  # 16 kHz tone: send it up to 48 kHz stereo the dumb way, three samples and two channels each
        for i in range(0, len(one), 2):
            stereo += one[i : i + 2] * 6
        m.streams[0].callback(bytes(stereo), 48000, {}, 0)
        got = await s.read(16000 * 2)
        await s.close()
        return got

    got = run(go())
    assert abs(len(got) / 2 - 16000) < 50 and abs(dominant_hz(got[: 16000 * 2 // 2 * 2]) - 880) < 20
    assert m.streams[0].stopped and m.streams[0].closed


def test_the_computer_sound_follows_the_output_when_the_default_changes_within_2_seconds():
    m = FakeModule()
    clock = FakeClock()
    b = WindowsBackend(m, sleep=clock.sleep, poll_s=2.0)
    events: list[tuple[str, float]] = []

    async def go():
        async def consume():
            async for ev in b.changes():
                events.append((ev, clock.now))

        task = asyncio.create_task(consume())
        try:
            await until(lambda: clock.now > START_S + 6)  # a few polls with nothing changed
            assert not events
            m.default_loopback = 4  # a headset is plugged in and made the default
            changed_at = clock.now
            await until(lambda: events)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return changed_at

    changed_at = run(go())
    assert events[0][0] == "server" and events[0][1] - changed_at <= 2.0
    assert run(WindowsBackend(m).resolve("system", "system")).target == "4"


def test_a_microphone_that_is_gone_falls_back_to_the_default_and_a_tab_is_refused():
    b = WindowsBackend(FakeModule())
    r = run(b.resolve("mic:Gone (USB)", "mic"))
    assert r.input_id == "mic:default" and r.fell_back_to == "mic:default" and "not plugged in" in r.note
    with pytest.raises(CaptureUnavailable, match="browser"):
        run(b.resolve("tab", "tab"))


def test_there_is_no_meeting_app_hint_on_windows_yet():
    assert run(WindowsBackend(FakeModule()).mic_streams()) == []


def test_downmix_and_resample_keep_the_pitch_and_the_length():
    import numpy as np

    mono = np.frombuffer(tone(1, 500), dtype="<i2")
    stereo = np.repeat(mono, 2).astype("<i2").tobytes()
    out = to_mono_16k(stereo, 2, 16000)
    assert len(out) == len(tone(1, 500)) and abs(dominant_hz(out) - 500) < 5
    assert abs(len(to_mono_16k(bytes(44100 * 2), 1, 44100)) / 2 - 16000) < 3
