"""The Linux backend against a real PipeWire, with virtual devices only: two null sinks that this test loads and unloads, and a tone played into each. No microphone,
speaker or other hardware is touched. The test skips when `pactl`, `pw-record` or `pw-play` is missing or no sound server answers."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess

import numpy as np
import pytest
import soundfile as sf

from texzel_tray.capture.backend import Resolved
from texzel_tray.capture.linux import PipewireBackend
from tests.support.capturefakes import RATE, dominant_hz

TOOLS = ("pactl", "pw-record", "pw-play")


def sound_server_answers() -> bool:
    if not all(shutil.which(t) for t in TOOLS):
        return False
    try:
        return subprocess.run(["pactl", "info"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not sound_server_answers(), reason="needs pactl, pw-record, pw-play and a running PipeWire")


def load_null_sink(name: str) -> str:
    out = subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={name}", "channel_map=front-left,front-right"], capture_output=True, text=True, timeout=10, check=True)
    return out.stdout.strip()


def tone_wav(path, hz: float, seconds: float = 6.0) -> str:
    t = np.arange(int(seconds * 48000)) / 48000
    sf.write(path, (0.3 * np.sin(2 * np.pi * hz * t)).astype("float32"), 48000)
    return str(path)


def energy_at(pcm: bytes, hz: float) -> float:
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    k = round(hz * len(x) / RATE)
    return float(spectrum[max(0, k - 3) : k + 4].sum())


async def grab(backend: PipewireBackend, r: Resolved, seconds: float) -> bytes:
    stream = await backend.open(r)
    got = bytearray()
    try:
        async with asyncio.timeout(seconds + 10):
            while len(got) < seconds * RATE * 2:
                chunk = await stream.read(3200)
                if not chunk:
                    break
                got += chunk
    finally:
        await stream.close()
    return bytes(got)


def test_two_virtual_devices_give_two_mono_recordings_that_do_not_mix(tmp_path):
    system_sink, mic_sink, virtual_mic = f"texzel_test_a_{os.getpid()}", f"texzel_test_b_{os.getpid()}", f"texzel_test_mic_{os.getpid()}"
    modules: list[str] = []
    players: list[subprocess.Popen] = []
    try:
        modules += [load_null_sink(system_sink), load_null_sink(mic_sink)]
        # a virtual microphone: a real source node that carries what plays on the second sink
        players.append(subprocess.Popen(["pw-loopback", "-n", virtual_mic, "-C", mic_sink, "-i", "stream.capture.sink=true", "-o", f"media.class=Audio/Source node.name={virtual_mic}"],
                                        stderr=subprocess.DEVNULL))
        players += [subprocess.Popen(["pw-play", "--target", system_sink, tone_wav(tmp_path / "a.wav", 700)], stderr=subprocess.DEVNULL),
                    subprocess.Popen(["pw-play", "--target", mic_sink, tone_wav(tmp_path / "b.wav", 1900)], stderr=subprocess.DEVNULL)]
        backend = PipewireBackend()

        async def go():
            await asyncio.sleep(1)  # the virtual microphone needs a moment to appear
            # the computer sound: what plays on the sink, recorded with stream.capture.sink. The microphone: the virtual source, named like an explicitly chosen microphone.
            return await asyncio.gather(grab(backend, Resolved("system", system_sink, sink=True), 3), grab(backend, Resolved("mic:virtual", virtual_mic), 3))

        system_pcm, mic_pcm = asyncio.run(go())
    finally:
        for p in players:
            p.terminate()
        for p in players:
            p.wait(5)
        for m in reversed(modules):
            subprocess.run(["pactl", "unload-module", m], capture_output=True, timeout=10)
    assert len(system_pcm) > 2 * RATE * 2 and len(mic_pcm) > 2 * RATE * 2  # at least 2 seconds of 16 kHz mono 16 bit each
    last = RATE * 2 * 2  # the last 2 seconds: both tones play by then
    s, m = system_pcm[-last:], mic_pcm[-last:]
    assert abs(dominant_hz(s) - 700) < 15 and abs(dominant_hz(m) - 1900) < 15
    assert energy_at(s, 1900) < 0.05 * energy_at(s, 700) and energy_at(m, 700) < 0.05 * energy_at(m, 1900)  # each one holds its own sound and not the other's
