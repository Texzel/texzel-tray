"""The firmware's native_sim recorder as a device the update tests can power on, reset and cut (WP-U1).

native_sim has no MCUboot, so the part a bootloader does between two runs is done here by `mfbootsim` (texzel-fw `tools/bootsim`), which is MCUboot's own
bootutil code on a flash simulator. The two share one flash file: the application, over SMP, writes an image into slot 1 and asks for a test swap (MCUboot's own
trailer); when the process ends (a reset exits native_sim), `boot()` here runs the real bootloader code on the same file, and the program started next is the one
whose image is now in slot 0. Which program that is comes from the header in slot 0, so a swap, a revert and a refused image all show as the version that runs.

What this does not carry: the Bluetooth transport (SMP goes over UDP on the loopback), and the real flash controller (docs/update-proof.md, "what needs hardware")."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .smp import LinkLost, Smp, SmpError

OUT = Path(os.environ.get("MF_OUT", Path.home() / ".cache" / "mf-build")) / "sim-update"
FLASH_BYTES = 2 * 1024 * 1024  # native_sim's flash simulator


def manifest() -> dict | None:
    """The images `tools/sim_update_images` built, or None when they are not there (the tests skip)."""
    p = OUT / "manifest.json"
    if not p.exists():
        return None
    m = json.loads(p.read_text())
    return m if all(Path(v["exe"]).exists() and Path(v["signed"]).exists() for v in m.values()) else None


def firmware_dir(firmware: str | os.PathLike | None = None) -> Path:
    """The texzel-fw checkout: the argument, else the TEXZEL_FIRMWARE environment variable. There is no default location."""
    chosen = firmware or os.environ.get("TEXZEL_FIRMWARE")
    if not chosen:
        raise FileNotFoundError(
            "no firmware checkout: set TEXZEL_FIRMWARE or pass firmware= to NativeRecorder "
            "(a texzel-fw checkout with tools/sim_update_images and tools/bootsim/build done)"
        )
    return Path(chosen)


def bootsim(firmware: str | os.PathLike | None = None):
    """The firmware's own module for the bootloader side (tools/bootsim/mfimg.py), or None when no checkout is given or mfbootsim is not built."""
    try:
        root = firmware_dir(firmware)
    except FileNotFoundError:
        return None
    sys.path.insert(0, str(root / "tools" / "bootsim"))
    try:
        import mfimg

        mfimg.binary("nativesim")
        return mfimg
    except (ImportError, FileNotFoundError):
        return None
    finally:
        sys.path.pop(0)


def version_of(slot_version: str) -> str:
    """'0.2.0+0' as mfbootsim prints it, '0.2.0' as the image list and the server write it."""
    return slot_version.split("+")[0]


class NativeRecorder:
    """One simulated recorder on disk: a flash file, a card file, the programs by version, and the process that runs now."""

    def __init__(self, work: Path, port: int = 1337, firmware: str | os.PathLike | None = None):
        firmware_dir(firmware)  # a clear error when neither the argument nor TEXZEL_FIRMWARE is set
        mf = manifest()
        self.mfimg = bootsim(firmware)
        if mf is None or self.mfimg is None:
            raise FileNotFoundError("the native_sim images or mfbootsim are not built (texzel-fw tools/sim_update_images and tools/bootsim/build)")
        self.manifest, self.port = mf, port
        self.dir = Path(work)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.flash = self.dir / "flash.bin"
        self.sim = self.mfimg.Sim("nativesim", self.dir / "boot", dev0=self.flash)
        self.proc: subprocess.Popen | None = None
        self.log = self.dir / "sim.log"
        self.links: list[Smp] = []
        self.boots: list[dict] = []  # what the bootloader code did at each power on

    # ---- the factory: an erased flash with the first image in slot 0, programmed directly (no trailer, as a programmer leaves it)
    def provision(self, version: str) -> None:
        self.flash.write_bytes(b"\xff" * FLASH_BYTES)
        (self.dir / "card.img").unlink(missing_ok=True)
        self.sim.put("primary0", Path(self.manifest[version]["signed"]))

    # ---- power
    def slot(self, name: str = "primary0") -> dict:
        return self.sim.info()[name]

    def running_slot_version(self) -> str:
        h = self.slot()["header"]
        return version_of(h["version"]) if h else ""

    def power_on(self, timeout: float = 15.0) -> str:
        """The bootloader runs (swap, test boot, revert), then the program of the image in slot 0 starts. Returns that version."""
        assert self.proc is None or self.proc.poll() is not None, "already powered"
        self.boots.append(self.sim.boot())
        version = self.running_slot_version()
        if version not in self.manifest:
            raise RuntimeError(f"slot 0 holds {version or 'nothing'}: no program for it")
        out = open(self.log, "ab")
        out.write(f"\n==== power on, slot 0 is {version}, bootloader {self.boots[-1]}\n".encode())
        out.flush()
        args = [self.manifest[version]["exe"], "-rt", "-no-color", f"-flash={self.flash}", f"-card={self.dir / 'card.img'}", "-stop_at=600"]
        self.proc = subprocess.Popen(args, cwd=self.dir, stdout=out, stderr=subprocess.STDOUT)
        end = time.time() + timeout
        smp = Smp(port=self.port, timeout=0.3, retries=1)
        try:
            while time.time() < end:
                try:
                    smp.echo("up")
                    return version
                except (LinkLost, SmpError):
                    if self.proc.poll() is not None:
                        break
                    time.sleep(0.1)
        finally:
            smp.close()
        raise RuntimeError(f"the recorder ({version}) did not answer SMP: see {self.log}")

    def link(self, timeout: float = 2.0) -> Smp:
        s = Smp(port=self.port, timeout=timeout)
        self.links.append(s)
        return s

    def wait_reset(self, timeout: float = 10.0) -> bool:
        """After an SMP reset the process ends (native_sim reboots by exiting). True when it did."""
        assert self.proc is not None
        try:
            self.proc.wait(timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def power_cut(self) -> None:
        """The battery is pulled: no goodbye, whatever the flash holds stays."""
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def close(self) -> None:
        for s in self.links:
            s.close()
        self.power_cut()

    def running_version(self) -> str:
        """What the running program says it is (SMP image list, the active entry): the number the capability record carries."""
        s = self.link()
        try:
            active = [i for i in s.images() if i.get("active")]
            return active[0]["version"] if active else ""
        finally:
            s.close()
