"""The advertising schedule, written once (plan-firmware-offline-and-speech.md section 2, plan-priority-instructions.md 2.3).

A wearable does not dial out. It advertises, and a scanning relay connects, so the "retry schedule" is how often it advertises.
This is the reference the simulated wearable runs and the table the firmware core is tested against (`fixtures/schedule_*.tsv`).

`interval_ms` is 0 while the radio is off (the quiet part of a sleep cycle)."""

from __future__ import annotations

from typing import NamedTuple

from .models import AdvPolicy, AdvStep, Policy


class Adv(NamedTuple):
    phase: str
    interval_ms: int


PHASES = ("fast", "quick", "normal", "slow")  # the names of the first four steps, then "sleep"


def normal(adv: AdvPolicy, since_relay_s: int) -> Adv:
    """The schedule by time since a relay last held the device."""
    for i, step in enumerate(adv.steps):
        if since_relay_s < step.until_s:
            return Adv(PHASES[min(i, len(PHASES) - 1)], step.interval_ms)
    cycle = adv.sleep.on_s + adv.sleep.off_s
    pos = (since_relay_s - adv.steps[-1].until_s) % cycle
    return Adv("sleep", adv.sleep.interval_ms if pos < adv.sleep.on_s else 0)


def priority(steps: list[AdvStep], since_press_s: int) -> Adv | None:
    """After a memo, until a relay acknowledges it. None once the last step has run out: the normal schedule resumes."""
    for step in steps:
        if since_press_s < step.until_s:
            return Adv("priority", step.interval_ms)
    return None


def at(policy: Policy, since_relay_s: int, since_reset_s: int | None = None, since_press_s: int | None = None) -> Adv:
    """What the radio does now.

    `since_reset_s`: seconds since speech, a button press, the charger, a full segment above 80% or motion (None if never).
    `since_press_s`: seconds since the second press of a pending memo (None if no memo is pending).
    The fastest applicable interval wins. A pending memo never reaches a sleep cycle while its steps last."""
    base = normal(policy.advertising, since_relay_s)
    cands = [base]
    if since_reset_s is not None and since_reset_s < policy.advertising.fast_reset_s:
        cands.append(Adv("fast", policy.advertising.steps[0].interval_ms))
    if since_press_s is not None:
        pri = priority(policy.ptt.priority_advertising, since_press_s)
        if pri is not None:
            cands.append(pri)
            if base.interval_ms == 0:
                cands = [c for c in cands if c.interval_ms]
    live = [c for c in cands if c.interval_ms]
    return min(live, key=lambda c: (c.interval_ms, c.phase != "priority")) if live else base
