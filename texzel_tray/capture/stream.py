"""The command stream (`GET /api/v1/capture/stream?relay=<id>`, server sent events). The tray keeps it open all the time. The server ends it every 5 minutes, so
the tray also opens it again by itself, and after a failure it waits 2, 5, 10 and 30 seconds, then 60. The server never queues a command: it says what to do now
from the state of the meeting, so every connection hears the open commands again, and a repeat must do no harm (the recorder sees to that)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from ..api import PIN_CHANGED, NetworkFailure, StreamRefused, enc
from ..uploader import RetrySchedule
from .messages import CaptureCommand, parse

log = logging.getLogger("texzel_tray")

MAX_OPEN_S = 330.0  # a little over the 5 minutes of the server
CLEAN_RECONNECT_S = 2.0
STALE_START_S = 60.0


@dataclass
class SseEvent:
    event: str = "message"
    id: str = ""
    data: str = ""
    retry_ms: int | None = None


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[SseEvent]:
    """The events of a server sent events stream, from its lines."""
    ev, data = SseEvent(), []
    async for line in lines:
        if line == "":
            if data or ev.retry_ms is not None:  # the first event of the server only sets `retry`
                ev.data = "\n".join(data)
                yield ev
            ev, data = SseEvent(), []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            ev.event = value
        elif field == "id":
            ev.id = value
        elif field == "data":
            data.append(value)
        elif field == "retry" and value.isdigit():
            ev.retry_ms = int(value)


def is_stale_start(cmd: CaptureCommand, now_ms: int) -> bool:
    """A start that is older than 60 seconds is dropped: the person who asked for it is no longer waiting for it."""
    return cmd.action == "start" and now_ms - cmd.issued_at_ms > STALE_START_S * 1000


class CommandStream:
    def __init__(self, api_factory: Callable, relay_id: Callable[[], str], on_command: Callable[[CaptureCommand], Awaitable[None]],
                 on_connect: Callable[[], Awaitable[None]] | None = None, sleep=asyncio.sleep, max_open: float = MAX_OPEN_S):
        self.api_factory, self.relay_id, self.on_command, self.on_connect, self._sleep, self.max_open = api_factory, relay_id, on_command, on_connect, sleep, max_open
        self.connected = False
        self.error = ""
        self.connections = 0
        self._retry_s = CLEAN_RECONNECT_S

    async def run(self) -> None:
        failures = 0
        while True:
            try:
                await self.once()
                failures = 0
                delay = self._retry_s
            except StreamRefused as e:
                failures += 1
                self.error = {401: "The server did not accept the sign in of this computer.", 404: "The server does not know this computer. Pair it again."}.get(e.status, str(e))
                delay = RetrySchedule.after(failures)
            except NetworkFailure as e:
                failures += 1
                self.error = "The server's certificate changed. Pair again." if e.reason == PIN_CHANGED else f"The command stream failed: {e.reason}."
                delay = RetrySchedule.after(failures)
            except Exception as e:  # a bad pass must not end the stream
                failures += 1
                self.error = f"The command stream failed: {type(e).__name__}."
                log.warning("Capture: the command stream failed: %s: %s", type(e).__name__, e)
                delay = RetrySchedule.after(failures)
            self.connected = False
            await self._sleep(delay)

    async def once(self) -> None:
        """One connection, until the server ends it, the link breaks or `max_open` passes."""
        api = self.api_factory()
        first = True
        try:
            try:
                async with asyncio.timeout(self.max_open):
                    async for ev in parse_sse(api.stream_lines(f"/api/v1/capture/stream?relay={enc(self.relay_id())}")):
                        if first:
                            first, self.connected, self.error = False, True, ""
                            self.connections += 1
                            if self.on_connect:
                                await self.on_connect()
                        if ev.retry_ms is not None:
                            self._retry_s = max(0.5, min(30.0, ev.retry_ms / 1000))
                        if ev.event == "command" and ev.data:
                            await self._handle(ev)
            except TimeoutError:
                pass  # the time to open the stream again
        finally:
            await api.aclose()

    async def _handle(self, ev: SseEvent) -> None:
        try:
            cmd = parse("capture_command", ev.data)
        except ValueError as e:
            log.warning("Capture: a command was refused: %s", e)
            return
        try:
            await self.on_command(cmd)
        except Exception as e:
            log.warning("Capture: the command %s failed: %s: %s", cmd.command_id, type(e).__name__, e)
