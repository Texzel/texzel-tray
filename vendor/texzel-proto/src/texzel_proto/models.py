"""The relay protocol, version 1 (docs/spec-5-devices.md, plan-firmware-offline-and-speech.md, plan-priority-instructions.md 2.4).

One protocol for every wearable and every relay (the phone and the tray). These models are the source of truth: the JSON schemas in
`schemas/` are generated from them (`python -m texzel_proto.schema`), the fixtures in `fixtures/` are checked against them, and
the firmware repository runs its host tests on the same fixture files.

Rules that keep the firmware side small:

* Integers and strings only. A time is milliseconds, a level is whole dB, a ratio is a percentage. No floats, so the device parses
  and writes every message with a tiny integer-only JSON reader.
* Canonical text: keys sorted, no whitespace (`canonical`). Fixtures are stored that way, and the device writes the same bytes.
* A message the receiver does not know is refused, not guessed at (`extra="forbid"`). A change that older firmware must still read adds
  an optional field; anything else raises `VERSION`.

Names: the owner reads "Memos"; the wire and the code keep `instruction` (build plan, decision 12)."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_serializer, model_validator

VERSION = 1

# The class byte of a segment index entry (priority plan 2.1). `bulk` is made by the server and never exists on a device.
CLASS_BYTE = {"instruction": 0, "context": 1, "normal": 2}
DEVICE_CLASSES = tuple(CLASS_BYTE)

Klass = Literal["instruction", "context", "normal"]
SegmentState = Literal["new", "sent", "confirmed"]
UploadMode = Literal["immediate", "bursts", "charging", "manual"]
DetectMode = Literal["always_on", "push_to_talk", "always_record"]
Gesture = Literal["tap_tap", "hold"]
FullPolicy = Literal["stop", "overwrite_confirmed"]
StorageKind = Literal["sd_card", "sd_nand", "flash"]
StorageState = Literal["ok", "no_storage", "foreign_card", "blank_card", "io_error", "full"]
AdvPhase = Literal["fast", "quick", "normal", "slow", "sleep", "priority", "held"]
RamTier = Literal["small", "medium", "large"]
MicKind = Literal["pdm", "t5838", "i2s"]
RelayKind = Literal["phone", "tray"]
Press = Literal["single", "double", "triple", "hold"]
PRESSES = ("single", "double", "triple", "hold")
Output = Literal["haptic", "tone", "led"]
ACTION_ID = r"^[A-Za-z0-9_.:-]{1,15}$"  # an action id and a thread id: letters, digits and _ - . : (voice Ask protocol, WP-V1)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def canonical(obj: BaseModel | dict | list) -> str:
    """The one text form of a message: keys sorted, no spaces. Fixtures and the firmware's writer use it too."""
    data = obj.model_dump(mode="json", exclude_none=True, by_alias=True) if isinstance(obj, BaseModel) else obj
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


class Stamp(Model):
    """A moment on the wearable: its clock (corrected by the relay on sync) and its monotonic counter."""

    clock_ms: int = Field(ge=0)
    mono_ms: int = Field(ge=0)


# ---------------------------------------------------------------- capability record (sent when a relay connects)


class StorageCap(Model):
    kind: StorageKind = Field(title="Type")
    bytes: int = Field(gt=0)
    removable: bool
    card_detect: bool
    hours: int = Field(ge=0, description="Hours of recording it holds at about 15 MB an hour; the Devices page shows 'about 33 hours'")


class MicCap(Model):
    kind: MicKind = Field(title="Type")
    hw_wake: bool


class PttCap(Model):
    gestures: list[Gesture] = Field(min_length=1)
    max_s: int = Field(ge=10, le=120)
    haptic: bool


class UpdateRecord(Model):
    """How the last firmware update ended (WP-U3). `trial`: this image has not confirmed itself yet. `kept`: it did. `rolled_back`: the image of `version` failed and the
    bootloader brought the old one back; `why` says why (ble, storage, mic, confirm, unconfirmed or hang). A build with no trial boot does not report it."""

    state: Literal["trial", "kept", "rolled_back"]
    version: str | None = Field(default=None, min_length=1, max_length=24)
    why: str | None = Field(default=None, min_length=1, max_length=12)


class BootReason(Model):
    """Why the chip started this time (WP-WD1). `count` and `stuck` come only with `watchdog`: the watchdog resets in a row, and the loops that were stuck."""

    cause: Literal["power", "pin", "software", "watchdog", "brownout", "other"]
    count: int | None = Field(default=None, ge=1, le=255)
    stuck: list[Literal["app", "audio", "other"]] | None = Field(default=None, min_length=1)


class CapabilityRecord(Model):
    protocol: Literal[1] = VERSION
    device_id: str = Field(min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=32, description="What the owner sees: 'Omi DK2', 'Omi CV1', 'reSpeaker Clip', 'XIAO ESP32S3 Sense'")
    board: str = Field(min_length=1, max_length=32, description="The firmware's board directory")
    fw_version: str = Field(min_length=1, max_length=24)
    storage: StorageCap
    mic: MicCap
    wifi: bool
    motion: bool
    ram_tier: RamTier = Field(description="Sets the pre-roll and stall buffer sizes")
    battery_sensing: bool
    buttons: int = Field(ge=0, le=4)
    ptt: PttCap
    priority_classes: Literal[3] = 3
    presses: list[Press] | None = Field(default=None, min_length=1, description="The press patterns the firmware reads. A recorder that reports none reads only the old gesture")
    outputs: list[Output] | None = Field(default=None, description="What the board can do to tell the owner something. Written only with `presses`; it may be empty")
    protection: Literal["standard", "secure"] | None = Field(default=None, exclude=True, deprecated=True, description="Ignored. There is one firmware mode now. Records of older firmware carry it, and they are still read")
    bootloader: Literal["stock", "own"] | None = Field(default=None, exclude=True, deprecated=True, description="Ignored. A bootloader is never replaced. Records of older firmware carry it, and they are still read")
    fw_floor: str | None = Field(default=None, min_length=1, max_length=24, description="The version floor: the recorder refuses an image below it (WP-SEC14). The relay checks the same floor before it sends an image")
    image_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", description="SHA-256 of the running application image. The server compares it with the image it holds for fw_version and raises an alert on a difference")
    update: UpdateRecord | None = None
    boot_reason: BootReason | None = None
    profile: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*$", max_length=48, description="The device profile id, for example 'omi/dk2' (WP-PF1). The firmware embeds it. A build that has none leaves it out")
    profile_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", description="The SHA-256 of the profile file that the build embeds, 64 lowercase hex digits. The server compares it with its own copy")
    clusters: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]*$", max_length=24)], dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=24)], bool | int | str]] | None = Field(
        default=None, max_length=17, description="Live values that the profile file cannot know, by cluster: `off` (a cluster that this build turns off), `free_app_bytes`, `host_api`")

    @model_validator(mode="after")
    def _outputs_come_with_presses(self):
        """The recorder writes `outputs` only when it writes `presses`, and a list never names a pattern or an output twice."""
        if self.outputs is not None and self.presses is None:
            raise ValueError("outputs are reported only together with presses")
        for name in ("presses", "outputs"):
            got = getattr(self, name)
            if got is not None and len(set(got)) != len(got):
                raise ValueError(f"{name} names one item twice")
        return self


# ---------------------------------------------------------------- status (read on every connect, and inside every relay report)


class Pending(Model):
    """What the device holds that has not reached a relay. A relay that sees `instruction` above 0 pulls at once."""

    instruction: int = Field(ge=0)
    context: int = Field(ge=0)
    oldest_instruction_at: Stamp | None = None


class StorageStatus(Model):
    state: StorageState
    used_bytes: int = Field(ge=0)
    total_bytes: int = Field(ge=0)
    worst_stall_ms: int = Field(ge=0)
    unconfirmed: int = Field(ge=0, description="Segments in state new or sent")
    lost_unconfirmed: int = Field(ge=0, description="Segments overwritten before the server confirmed them; each wrote a marker")


class DeviceStatus(Model):
    protocol: Literal[1] = VERSION
    device_id: str = Field(min_length=1, max_length=32)
    at: Stamp
    battery_pct: int = Field(ge=0, le=100)
    charging: bool
    storage: StorageStatus
    pending: Pending
    adv_phase: AdvPhase
    recording: bool
    policy_version: int = Field(ge=0)


# ---------------------------------------------------------------- segment index entry


class PttSpan(Model):
    """Marks the stretch of an ambient segment that was written while a memo was captured; the server cuts it (WP-18 span model)."""

    start_ms: int = Field(ge=0, description="Offset into the segment")
    end_ms: int = Field(ge=0)


class CueMark(Model):
    """A cue that sounded or buzzed during a segment, as an offset from its start and how long it lasts (the DK2 hears its own tones)."""

    at_ms: int = Field(ge=0)
    len_ms: int = Field(ge=0)


class SegmentRecord(Model):
    """One entry of the segment index (firmware plan 1) with the class fields of the priority plan 2.1 and the anchor of audio pipeline 5.5."""

    protocol: Literal[1] = VERSION
    device_id: str = Field(min_length=1, max_length=32)
    recording_id: str = Field(min_length=1, max_length=32, description="A memo is its own recording id, with its own segments")
    seq: int = Field(ge=0)
    start: Stamp
    length_ms: int = Field(gt=0)
    packets: int = Field(gt=0, description="Opus packets in the segment")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: SegmentState
    klass: Klass = Field(alias="class")
    ptt_pressed_at: Stamp | None = None
    ptt_released_at: Stamp | None = None
    context_for: str | None = Field(default=None, description="The memo recording id a context segment belongs to")
    ptt_span: PttSpan | None = None
    wall_start_ms: int | None = Field(default=None, ge=0, description="The segment anchor: epoch ms, set once a relay has corrected the clock")
    press: Press | None = Field(default=None, description="The pattern that started the capture. Left out for a turn opened by `listen`")
    action: str | None = Field(default=None, pattern=ACTION_ID, description="The action id the policy gave the pattern; for a turn, the id of the `listen` command")
    cue_marks: list[CueMark] | None = Field(default=None, min_length=1, max_length=3, description="When a cue sounded, so the server cuts 150 ms around each before ASR")
    thread_id: str | None = Field(default=None, pattern=ACTION_ID, description="Only for a turn opened by `listen`: the thread the command named")
    turn: int | None = Field(default=None, ge=1, le=65535, description="Only for a turn, when the command named one")

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)


# ---------------------------------------------------------------- policy (server to relay to device)


class AdvStep(Model):
    until_s: int = Field(gt=0, description="This step lasts until this many seconds after the trigger")
    interval_ms: int = Field(ge=20, le=10240)


class AdvSleep(Model):
    on_s: int = Field(gt=0)
    interval_ms: int = Field(ge=20, le=10240)
    off_s: int = Field(gt=0)


class AdvPolicy(Model):
    steps: list[AdvStep] = Field(min_length=1, description="Fast, quick, normal and slow, by time since the last relay")
    sleep: AdvSleep = Field(description="After the last step: advertise on_s, radio off off_s, repeating")
    fast_reset_s: int = Field(gt=0, description="Speech, a button press, the charger, a full segment above 80% and motion jump back to fast for this long")


class UploadPolicy(Model):
    mode: UploadMode
    burst_minutes: int = Field(ge=1, le=1440)


class DetectorPolicy(Model):
    mode: DetectMode
    threshold_db: int = Field(ge=3, le=30, description="How far above the background speech must rise to start recording")
    hangover_s: int = Field(ge=1, le=60)
    preroll_s: int = Field(ge=1, le=5)


class StoragePolicy(Model):
    warn_pct: int = Field(ge=50, le=99)
    full_pct: int = Field(ge=51, le=100)
    on_full: FullPolicy


class PttPolicy(Model):
    gesture: Gesture
    max_s: int = Field(ge=10, le=120)
    context_window_s: int = Field(ge=0, le=3600)
    discard_without_speech_s: int = Field(ge=1, le=30)
    priority_advertising: list[AdvStep] = Field(min_length=1, description="After a memo, until a relay acknowledges it; the last step lasts until its until_s, then the normal schedule resumes")


CueName = Literal["memo", "ask", "none"]
OFF = "off"


def _drop_none(*names: str):
    """A serializer that leaves out the named keys when they are None. The reply of the report route keeps its nulls, but a recorder that is `off` must carry only its id, and a
    policy for a recorder that does not know `buttons` must not have the key, so these keys are written only when they have a value."""

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        for name in names:
            if data.get(name) is None:
                data.pop(name, None)
        return data

    return _serialize


class ButtonAction(Model):
    """What one press pattern does. `action` is an id the device never reads: it copies it into the segment. `off` means the pattern does nothing and carries no other key.
    Any other action needs all three: the cue that plays when it starts, whether the relay sends `listen` after a spoken reply, and the silence that ends the capture
    (0 means only a press ends it)."""

    action: str = Field(pattern=ACTION_ID)
    cue: CueName | None = None
    listen_after_reply: bool | None = None
    silence_end_ms: int | None = Field(default=None, ge=0, le=30000, description="0, or 1000 to 30000. The wire name is milliseconds because the default wait is 1.5 s; Settings shows seconds")
    _no_nulls = _drop_none("cue", "listen_after_reply", "silence_end_ms")

    @model_validator(mode="after")
    def _off_or_whole(self):
        rest = (self.cue, self.listen_after_reply, self.silence_end_ms)
        if self.action == OFF:
            if any(v is not None for v in rest):
                raise ValueError("an action that is off carries only its id")
        elif any(v is None for v in rest):
            raise ValueError("an action that is not off needs cue, listen_after_reply and silence_end_ms")
        elif 0 < self.silence_end_ms < 1000:
            raise ValueError("silence_end_ms is 0, or 1000 to 30000")
        return self


class ButtonsPolicy(Model):
    """The Buttons map of the recording rules (WP-V2): one entry for each press pattern, and the wait after a release that counts presses. It is part of the policy and
    the rules, so it has their version. A policy with no such block is valid: the recorder uses the default map."""

    single: ButtonAction
    double: ButtonAction
    triple: ButtonAction
    hold: ButtonAction
    tap_window_ms: int = Field(default=400, ge=150, le=1000, description="The wait after a release. Settings offers 250, 400 and 600")


def default_buttons() -> ButtonsPolicy:
    """Press is Memo, Double press is Ask, Triple press and Hold are off (plan-voice-ask D2). The firmware ships the same map."""
    return ButtonsPolicy(
        single=ButtonAction(action="memo", cue="memo", listen_after_reply=False, silence_end_ms=0),
        double=ButtonAction(action="ask", cue="ask", listen_after_reply=True, silence_end_ms=1500),
        triple=ButtonAction(action=OFF), hold=ButtonAction(action=OFF), tap_window_ms=400,
    )


class Policy(Model):
    protocol: Literal[1] = VERSION
    version: int = Field(ge=0, description="Each save of the recording rules makes a new number; a recording keeps the one it started with")
    upload: UploadPolicy
    advertising: AdvPolicy
    detector: DetectorPolicy
    storage: StoragePolicy
    ptt: PttPolicy
    buttons: ButtonsPolicy | None = Field(default=None, description="Written for a recorder that reports `presses`; left out, the recorder uses the default map")
    _no_nulls = _drop_none("buttons")


def default_policy(version: int = 1) -> Policy:
    """The fixed defaults while recording rules are NEXT (build plan decision 2). The firmware ships the same numbers."""
    return Policy(
        version=version,
        upload=UploadPolicy(mode="bursts", burst_minutes=30),
        advertising=AdvPolicy(
            steps=[
                AdvStep(until_s=30, interval_ms=100),
                AdvStep(until_s=120, interval_ms=500),
                AdvStep(until_s=600, interval_ms=1000),
                AdvStep(until_s=1800, interval_ms=2000),
            ],
            sleep=AdvSleep(on_s=5, interval_ms=1000, off_s=55),
            fast_reset_s=30,
        ),
        detector=DetectorPolicy(mode="always_on", threshold_db=9, hangover_s=10, preroll_s=3),
        storage=StoragePolicy(warn_pct=80, full_pct=95, on_full="stop"),
        ptt=PttPolicy(
            gesture="tap_tap",
            max_s=60,
            context_window_s=600,
            discard_without_speech_s=5,
            priority_advertising=[
                AdvStep(until_s=120, interval_ms=100),
                AdvStep(until_s=600, interval_ms=250),
                AdvStep(until_s=7200, interval_ms=1000),
            ],
        ),
    )


# ---------------------------------------------------------------- commands (relay to device) and notifications (device to relay)


class SegmentRef(Model):
    recording_id: str = Field(min_length=1, max_length=32)
    seqs: list[int] = Field(min_length=1, max_length=64)


class CmdConfirm(Model):
    """The server confirmed these segments (step 4 of the deletion chain). The device deletes the audio and marks them confirmed."""

    cmd: Literal["confirm"] = "confirm"
    segments: list[SegmentRef] = Field(min_length=1)


class CmdMarkSent(Model):
    """A relay acknowledged these segments: state `sent`, still kept on the device."""

    cmd: Literal["mark_sent"] = "mark_sent"
    segments: list[SegmentRef] = Field(min_length=1)


class CmdAckPriority(Model):
    """A relay holds every pending memo: the priority advertising schedule ends."""

    cmd: Literal["ack_priority"] = "ack_priority"
    recording_ids: list[str] = Field(min_length=1)


class CmdSetPolicy(Model):
    cmd: Literal["set_policy"] = "set_policy"
    policy: Policy


class CmdSetOrder(Model):
    cmd: Literal["set_order"] = "set_order"
    relays: list[str] = Field(max_length=4, description="Relay ids, best first; the device keeps at most 4")
    version: int = Field(ge=0)


class CmdHandover(Model):
    cmd: Literal["handover"] = "handover"
    relay_id: str


class CmdRelease(Model):
    cmd: Literal["release"] = "release"


class CmdSetTime(Model):
    cmd: Literal["set_time"] = "set_time"
    wall_ms: int = Field(ge=0, description="Epoch ms now; the device sets its clock and keeps its monotonic counter")


class CmdFormat(Model):
    """Only after the owner confirmed in the app: a blank or foreign card is formatted for this device."""

    cmd: Literal["format_card"] = "format_card"
    confirmed: Literal[True] = True


NO_POWER_OFF_BOARDS = ("respeaker_clip", "xiao_esp32s3")  # no power off: the Clip's shutdown goes through the nPM1300, which is not wired; the XIAO has none (texzel-fw boards/*/README.md)


def can_power_off(board: str) -> bool:
    return board not in NO_POWER_OFF_BOARDS


class CmdPowerOff(Model):
    """Only after the owner confirmed in the app: the recorder acknowledges (`NoteAck` with `cmd` power_off), then powers off. The acknowledgement is sent
    before the power goes, never after. A board with no power off (the reSpeaker Clip) refuses the command and sends no acknowledgement."""

    cmd: Literal["power_off"] = "power_off"
    confirmed: Literal[True]  # required: the firmware refuses a power_off that does not say true


class CmdReadSegment(Model):
    """Read the stored bytes of a closed segment, a range at a time (WP-34c, `transfer.py` for the frames that answer it).

    The device answers with a `segment_read` note and then chunk frames on the data characteristic. Reading changes nothing on the device:
    it keeps the audio until the server's confirmation. A relay that lost the link asks again from the first byte it does not hold."""

    cmd: Literal["read_segment"] = "read_segment"
    recording_id: str = Field(min_length=1, max_length=32)
    seq: int = Field(ge=0, le=0xFFFFFFFF)
    offset: int = Field(ge=0, le=0xFFFFFFFF, description="First byte of the range inside the segment")
    length: int = Field(ge=1, le=4_194_304, description="Bytes wanted; the device clamps it to the end of the segment")
    chunk: int = Field(ge=16, le=512, description="Payload bytes per frame; the device lowers it to what one notification carries")
    tag: int = Field(ge=0, le=0xFFFF, description="Echoed in the answer and in every frame, so frames of an earlier request are told apart")


OfferReason = Literal["connect", "burst", "live", "manual"]
OFFER_PAGE = 2  # segments in one `offer` note: a note is at most 1536 bytes on the device (1024 before WP-V1) and a segment entry is about 330


class CmdOffer(Model):
    """Ask what the device holds that it would hand over now (WP-29b). The answer is an `offer` note with the first page, and a relay asks
    again with the next `start` until it has `total` entries. The list is in send order (memos oldest first, their context newest first,
    then the backlog the upload policy allows for `reason`). Asking changes nothing on the device except that a first page (`start` 0)
    counts as a pull for the burst timer. A recorder on older firmware does not know the command; the relay then uses the segment records it
    notified after the connect."""

    cmd: Literal["offer"] = "offer"
    reason: OfferReason = Field(description="Why the relay asks: a connect, a burst, a live pull (a memo is pending) or the owner's Sync")
    start: int = Field(ge=0, le=255, description="Index of the first entry wanted; 0 for the first page")
    tag: int = Field(ge=0, le=0xFFFF, description="Echoed in the answer, so the answer of an earlier ask is told apart")


class CmdSigned(Model):
    """A command the server signed for an enrolled recorder (WP-SEC10, docs/sec10-server-api.md). It is a message from the server to the relay, not one the recorder
    parses: the relay writes `wire` to the command characteristic as it is, byte for byte. The recorder checks the signature over the exact text of the command inside,
    so the relay must not read it, change it or write it again. `name` and `exp` (epoch seconds) are for the relay's log and for a command it can no longer deliver."""

    cmd: Literal["signed"] = "signed"
    name: str = Field(min_length=1, max_length=24, description="The command inside the envelope, for example capture")
    ctr: int = Field(ge=1, description="The counter of this command; the recorder accepts only a counter above the last one")
    exp: int = Field(ge=1, description="Epoch seconds. The recorder refuses the command after this moment")
    wire: str = Field(min_length=2, max_length=2048, description="The envelope text to write to the recorder")


CueKind = Literal["done", "error", "processing", "conversation_over"]
LISTEN_WAIT_MAX = 30


class CmdCue(Model):
    """Play one of the cues a relay may ask for (WP-V2, docs/voice-ask-protocol.md section 7). The start cues are the recorder's own, so a relay cannot ask for them. A board
    with no motor, speaker or LED answers and plays nothing. The recorder runs it only when the server key signed it."""

    cmd: Literal["cue"] = "cue"
    kind: CueKind = Field(title="Type")


class CmdListen(Model):
    """Open the microphone for the reply wait of a conversation, with no cue. The turn that follows is a segment that carries `thread_id` (and `turn`, and `action`).
    Signed by the server key. The answers are `started` or `refused` at once, then `timeout` or `stopped` when nobody speaks."""

    cmd: Literal["listen"] = "listen"
    thread_id: str = Field(pattern=ACTION_ID)
    wait_s: int = Field(ge=1, le=LISTEN_WAIT_MAX, description="How long to wait for the owner to start speaking")
    action: str | None = Field(default=None, pattern=ACTION_ID, description="Not off; the recorder uses ask when it is left out. Copied into the segment")
    turn: int | None = Field(default=None, ge=1, le=65535)

    @model_validator(mode="after")
    def _action_is_not_off(self):
        if self.action == OFF:
            raise ValueError("listen cannot run the action off")
        return self


Command = Annotated[
    CmdConfirm | CmdMarkSent | CmdAckPriority | CmdSetPolicy | CmdSetOrder | CmdHandover | CmdRelease | CmdSetTime | CmdFormat | CmdPowerOff | CmdReadSegment | CmdOffer
    | CmdCue | CmdListen | CmdSigned,
    Field(discriminator="cmd"),
]


class NotePriorityReady(Model):
    """A memo capture closed, or its pieces are ready, on an open connection: the relay pulls at once."""

    note: Literal["priority_ready"] = "priority_ready"
    recording_id: str
    segments: list[int] = Field(min_length=1)


class NoteStorage(Model):
    """Storage crossed 80% (`warn`), reached the full policy (`full`), or has a problem (`no_storage`, `io_error`, `foreign_card`)."""

    note: Literal["storage"] = "storage"
    level: Literal["warn", "full", "no_storage", "io_error", "foreign_card", "blank_card"]
    used_pct: int = Field(ge=0, le=100)


class NoteLost(Model):
    """Unconfirmed audio had to be overwritten; the Devices page and Activity say exactly what was lost."""

    note: Literal["lost"] = "lost"
    recording_id: str
    seqs: list[int] = Field(min_length=1)


class NoteGap(Model):
    """A stretch with no storage (card pulled): the gap is logged with its times."""

    note: Literal["gap"] = "gap"
    start: Stamp
    end: Stamp


ReadStatus = Literal["ok", "gone", "not_closed", "bad_range"]


class NoteSegmentRead(Model):
    """The answer to `read_segment`: what the frames that follow carry. Frames follow only when `status` is `ok`."""

    note: Literal["segment_read"] = "segment_read"
    recording_id: str
    seq: int = Field(ge=0)
    tag: int = Field(ge=0, le=0xFFFF)
    size: int = Field(ge=0, description="Bytes in the segment; their sha256 is the segment's `sha256`")
    offset: int = Field(ge=0)
    length: int = Field(ge=0, description="Bytes that follow, after clamping to the end of the segment; 0 unless `ok`")
    status: ReadStatus = Field(description="gone: no such segment or its audio was freed; not_closed: still being written; bad_range: offset past the end")


class NoteAck(Model):
    """The answer to `mark_sent` and `confirm`: the segments the command named are now in that state (or past it, or gone, which a
    repeated command meets). A relay that does not see it repeats the command; nothing is harmed. Only `confirm` lets the device free audio."""

    note: Literal["ack"] = "ack"
    cmd: Literal["mark_sent", "confirm", "power_off", "cue"]
    segments: list[SegmentRef] | None = Field(default=None, min_length=1, description="The segments a `mark_sent` or `confirm` named; never present for `power_off` or `cue`")
    kind: CueKind | None = Field(default=None, title="Type", description="Only for the answer to `cue`: the cue that was asked for")

    @model_validator(mode="after")
    def _segments_fit_the_command(self):
        """`{"cmd":"power_off","note":"ack"}` names nothing. It is sent before the recorder powers off, never after. The answer to `cue` names the cue and no segments."""
        if self.cmd == "cue":
            if self.kind is None or self.segments is not None:
                raise ValueError("an acknowledgement of cue names the kind and no segments")
        elif self.kind is not None:
            raise ValueError("only an acknowledgement of cue has a kind")
        elif (self.cmd == "power_off") != (self.segments is None):
            raise ValueError("an acknowledgement of power_off has no segments, and every other one has")
        return self


ListenRefusal = Literal["busy", "low_battery", "storage_error", "power_off"]


class NoteListen(Model):
    """The notes of `listen`, each with `cmd` listen and the thread id. `started` and `refused` answer the command. `timeout` (nobody spoke within `wait_s`) and
    `stopped` (the owner pressed before speaking) come by themselves, and the capture is dropped. If the owner does speak, there is no note: the turn is a segment."""

    cmd: Literal["listen"] = "listen"
    note: Literal["started", "refused", "timeout", "stopped"]
    thread_id: str = Field(pattern=ACTION_ID)
    reason: ListenRefusal | Literal["button"] | None = Field(default=None, description="`refused` says why; `stopped` says button; the others have none")

    @model_validator(mode="after")
    def _reason_fits_the_note(self):
        want = {"refused": ("busy", "low_battery", "storage_error", "power_off"), "stopped": ("button",)}.get(self.note)
        if (self.reason is None) != (want is None) or (want is not None and self.reason not in want):
            raise ValueError("refused has a refusal reason, stopped has button, and the other notes have no reason")
        return self


class OfferedSegment(Model):
    """One entry of an offer: a segment index entry (`SegmentRecord` without the protocol and device id, which the link already gives) and its size."""

    recording_id: str = Field(min_length=1, max_length=32)
    seq: int = Field(ge=0)
    start: Stamp
    length_ms: int = Field(gt=0)
    packets: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: SegmentState
    klass: Klass = Field(alias="class")
    size: int = Field(ge=0, description="Bytes of the stored segment; what `read_segment` will deliver")
    ptt_pressed_at: Stamp | None = None
    ptt_released_at: Stamp | None = None
    context_for: str | None = None
    ptt_span: PttSpan | None = None
    wall_start_ms: int | None = Field(default=None, ge=0)
    press: Press | None = Field(default=None, description="The pattern that started the capture. Left out for a turn opened by `listen`")
    action: str | None = Field(default=None, pattern=ACTION_ID, description="The action id the policy gave the pattern; for a turn, the id of the `listen` command")
    cue_marks: list[CueMark] | None = Field(default=None, min_length=1, max_length=3, description="When a cue sounded, so the server cuts 150 ms around each before ASR")
    thread_id: str | None = Field(default=None, pattern=ACTION_ID, description="Only for a turn opened by `listen`: the thread the command named")
    turn: int | None = Field(default=None, ge=1, le=65535, description="Only for a turn, when the command named one")

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    def record(self, device_id: str) -> SegmentRecord:
        """The index entry the relay plans an upload from."""
        data = self.model_dump(by_alias=True, exclude={"size"})
        return SegmentRecord.model_validate({**data, "protocol": VERSION, "device_id": device_id}, strict=False)


class NoteOffer(Model):
    """The answer to `offer`: a page of at most `OFFER_PAGE` entries from index `start`, of `total` entries in all."""

    note: Literal["offer"] = "offer"
    tag: int = Field(ge=0, le=0xFFFF)
    start: int = Field(ge=0, le=255)
    total: int = Field(ge=0, le=255)
    segments: list[OfferedSegment] = Field(max_length=OFFER_PAGE)


Notification = Annotated[
    NotePriorityReady | NoteStorage | NoteLost | NoteGap | NoteSegmentRead | NoteAck | NoteOffer | NoteListen, Field(discriminator="note")
]


# ---------------------------------------------------------------- relay report (relay to server) and the reply


class PendingPriority(Model):
    """So the Devices page and Activity show 'Memo waiting on Omi 2 since 14:02'."""

    instruction: int = Field(ge=0)
    context: int = Field(ge=0)
    oldest_instruction_at: Stamp | None = None


class ReportDevice(Model):
    device_id: str = Field(min_length=1, max_length=32)
    held: bool
    rssi: int | None = Field(default=None, ge=-127, le=0)
    status: DeviceStatus | None = None
    capability: CapabilityRecord | None = Field(default=None, description="Sent on the first report after a connect and after a firmware change")
    pending_priority: PendingPriority


class RelayReport(Model):
    protocol: Literal[1] = VERSION
    relay_id: str = Field(min_length=1, max_length=32)
    kind: RelayKind = Field(title="Type")
    sent_at_ms: int = Field(ge=0, description="Epoch ms on the relay")
    policy_version: int = Field(ge=0, description="The version the relay holds; a newer one comes back in the reply")
    devices: list[ReportDevice]


class OrderEntry(Model):
    device_id: str
    version: int = Field(ge=0)
    relays: list[str] = Field(max_length=4)
    wire: str | None = Field(default=None, max_length=2048, description="For an enrolled recorder (WP-SEC10): the signed `set_order` envelope. The relay writes it as it is instead of making its own")

    @model_serializer(mode="wrap")
    def _no_empty_wire(self, handler):
        """A recorder that is not enrolled has no signed text: the key is left out, so its reply is the same as before WP-SEC10."""
        data = handler(self)
        if data.get("wire") is None:
            data.pop("wire", None)
        return data


class RecordingRules(Model):
    """The recording rules a relay applies to the next recording it starts (WP-N1, spec 5 criteria 17 to 20). `version` is the number of the rules, the same as the
    `Policy.version` that comes with it. A recording in progress keeps the rules it started with. Firmware constants (the 10 s activity hold) are not here."""

    version: int = Field(ge=0)
    mode: Literal["auto", "manual"] = Field(description="auto: recording starts when someone speaks; manual: the recorder's button starts and stops it")
    silence_s: int = Field(ge=0, le=86400, description="Silence that ends a recording (auto only); the recorder sends 10 s past the last voice on top")
    min_speech_s: int = Field(ge=0, le=3600, description="The least speech a recording must hold to be kept; shorter ones are discarded")
    max_min: int | None = Field(default=None, ge=1, le=1440, description="A recording longer than this is cut; None is no limit")
    phone_vad: bool = Field(description="The relay decides when someone is speaking, with its own detector")
    threshold: float = Field(ge=0, le=1, description="The relay detector's cutoff: lower picks up more speech")
    priority_max_min: int = Field(ge=1, le=1440, description="A priority recording (started with the button) stops by itself after this long")
    buttons: ButtonsPolicy | None = Field(default=None, description="The Buttons map of this version (WP-V2), for the relay's cues and its own button")
    _no_nulls = _drop_none("buttons")


class ReportReply(Model):
    """Reply to a report: the policy and the recording rules when newer, relay order changes, and commands. A command for a device that is gone is dropped, not queued.
    `save_battery` lists the recorders this relay holds that the owner set to Save battery (the relay syncs those in bursts and the rest as they record); it is sent
    in every reply, so turning it off reaches the relay too."""

    protocol: Literal[1] = VERSION
    policy: Policy | None = None
    rules: RecordingRules | None = None
    save_battery: list[str] | None = None
    order: list[OrderEntry] = []
    commands: list["DeviceCommand"] = []


class DeviceCommand(Model):
    device_id: str
    command: Command


ReportReply.model_rebuild()

# Every message kind, by the name its fixtures and schema file carry.
KINDS: dict[str, type[BaseModel] | TypeAdapter] = {
    "capability": CapabilityRecord,
    "status": DeviceStatus,
    "segment": SegmentRecord,
    "policy": Policy,
    "command": TypeAdapter(Command),
    "notification": TypeAdapter(Notification),
    "report": RelayReport,
    "reply": ReportReply,
}


def validate(kind: str, data: dict | str | bytes):
    """Parse and check one message. Raises pydantic's ValidationError when it does not fit."""
    target = KINDS[kind]
    text = data if isinstance(data, (str, bytes)) else json.dumps(data)  # strict models read JSON, as the wire does
    return target.validate_json(text) if isinstance(target, TypeAdapter) else target.model_validate_json(text)


def json_schema(kind: str) -> dict:
    target = KINDS[kind]
    schema = target.json_schema() if isinstance(target, TypeAdapter) else target.model_json_schema(by_alias=True)
    schema["$id"] = f"https://texzel.local/protocol/v{VERSION}/{kind}.json"
    return schema
