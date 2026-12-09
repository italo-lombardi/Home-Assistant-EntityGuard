"""Verify is judged AT ACK TIME while a slow enforce call is still in flight.

Prod v0.6.0-beta1 ("All Lights OFF"): a light GROUP whose blocking turn_off
only returns once a dead member's integration gives up (~13 s). The verify
armed only at the call's return: the card showed ENFORCING → CONDITIONAL →
VERIFYING, the in-call ACK was lost, and the cycle judged an automation's
later re-light → a forced corrective that bypassed conditions and delay.

Now the initial enforce pre-arms a timer-less verify marker before the await:
the in-call ACK confirms VERIFIED (or drops) immediately, the card reads
VERIFYING (never CONDITIONAL) until the cycle resolves, and the ~5 s deadline
starts only at the call's return when nothing resolved in-call.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.entity_guard import rule_engine
from custom_components.entity_guard.const import VERIFY_DELAY_SECONDS
from tests import test_verify_lifecycle as _vl
from tests.test_verify_lifecycle import (
    EVENT_CANCELLED,
    EVENT_ENFORCED,
    EVENT_VERIFIED,
    TARGET,
    _status_recorder,
)

harness = _vl.harness  # reuse the real-integration harness fixture

FLAG = "input_boolean.anyone_home"
MEMBERS = {"entity_id": ["light.lamp", "light.dead"]}


async def _yield() -> None:
    # Not block_till_done: it would wait on the parked service call.
    for _ in range(20):
        await asyncio.sleep(0)


def _group(hass, state: str) -> None:
    hass.states.async_set("light.lamp", state)
    hass.states.async_set(TARGET, state, MEMBERS)


class _Slow:
    """light.turn_off whose FIRST call optionally ACKs (group → off) and then
    parks until released; later calls comply in-call and return at once."""

    def __init__(self, harness, *, ack: bool = True) -> None:
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        hass = harness.hass

        async def _turn_off(call: ServiceCall) -> None:
            harness.calls.append(call)
            first = len(harness.calls) == 1
            if ack or not first:
                _group(hass, "off")
            if first:
                self.entered.set()
                await self.release.wait()

        hass.services.async_register("light", "turn_off", _turn_off)


async def _setup(harness, *, flag: str, ack: bool = True) -> _Slow:
    """Group target, rule 'on → off' with condition FLAG=off, delay 120."""
    hass = harness.hass
    hass.states.async_set(FLAG, flag)
    hass.states.async_set("light.dead", "unavailable")
    _group(hass, "off")
    slow = _Slow(harness, ack=ack)
    await harness.setup(
        flags=[{"entity": FLAG, "match_state": "off"}], delay_seconds=120
    )
    await harness.end_grace()
    return slow


async def _press(harness, slow: _Slow) -> asyncio.Task:
    """Re-light the group, press Test enforce, return once the call is parked."""
    hass = harness.hass
    _group(hass, "on")
    await harness.settle()
    press = hass.async_create_task(
        hass.services.async_call(
            "button",
            "press",
            {"entity_id": harness.test_enforce_button},
            blocking=True,
        )
    )
    await slow.entered.wait()
    await _yield()
    return press


async def _auto_enforce(harness, slow: _Slow) -> None:
    """Conditions met: re-light → automatic enforce after the 120 s delay;
    return once the call is parked (time fired WITHOUT settle)."""
    _group(harness.hass, "on")
    async_fire_time_changed(harness.hass, dt_util.utcnow() + timedelta(seconds=10_000))
    await slow.entered.wait()
    await _yield()


async def _release(harness, slow: _Slow, press: asyncio.Task | None = None) -> None:
    slow.release.set()
    if press is not None:
        await press
    await harness.settle()


def _status(harness) -> str:
    eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    return harness.hass.states.get(eid).state


async def test_forced_in_call_ack_verifies_at_ack_time_no_corrective(harness):
    """The prod sequence: enforcing → verifying → VERIFIED at the ACK (call
    still parked) → conditional only after; the automation's re-light while the
    call is parked draws no corrective."""
    slow = await _setup(harness, flag="on")  # condition unmet
    seen = _status_recorder(harness)
    resolved_at: list[int] = []
    harness.hass.bus.async_listen(
        EVENT_VERIFIED, callback(lambda _e: resolved_at.append(len(seen)))
    )
    press = await _press(harness, slow)

    # Resolved at ACK time, while the group call is still in flight.
    verified = harness.events[EVENT_VERIFIED]
    assert [(v["attempts"], v["forced"]) for v in verified] == [(1, True)]

    _group(harness.hass, "on")  # automation re-lights, call still parked
    await _yield()
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert len(harness.calls) == 1
    assert len(harness.events[EVENT_VERIFIED]) == 1
    assert harness.events[EVENT_CANCELLED] == []
    # press → resolution: enforcing, verifying, never conditional.
    start = seen.index("enforcing")
    pre = seen[start : resolved_at[0]]
    assert pre[-1] == "verifying"
    assert "conditional" not in pre
    assert _status(harness) == "conditional"
    assert harness.engine._pending_verifications == {}


async def test_no_in_call_ack_deadline_starts_at_return(harness):
    """Deaf target, slow call: no corrective while the call is in flight (even
    far past 5 s); the deadline is armed only once the call returns."""
    slow = await _setup(harness, flag="on", ack=False)
    arms: list[bool] = []
    real = rule_engine.async_call_later

    def _spy(hass, delay, job):
        if delay == VERIFY_DELAY_SECONDS:
            arms.append(slow.release.is_set())
        return real(hass, delay, job)

    with patch.object(rule_engine, "async_call_later", _spy):
        seen = _status_recorder(harness)
        press = await _press(harness, slow)
        # Past the 5 s deadline, under ENFORCE_TIMEOUT_SECONDS (30).
        async_fire_time_changed(harness.hass, dt_util.utcnow() + timedelta(seconds=20))
        await _yield()
        assert len(harness.calls) == 1  # no corrective while in flight
        assert arms == []  # no deadline armed while in flight
        assert seen[-1] == "verifying"
        await _release(harness, slow, press)
        assert arms == [True]  # armed at the return
        await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert len(harness.calls) == 2  # deadline → one corrective (it complies)
    verified = harness.events[EVENT_VERIFIED]
    assert [(v["attempts"], v["forced"]) for v in verified] == [(2, True)]


async def test_automatic_in_call_ack_verifies_relight_enforced_per_rule(harness):
    """Conditions met: the in-call ACK verifies the automatic cycle at once; the
    re-light is a NEW trigger, enforced per the rule after its own delay, not
    by a corrective of the old cycle."""
    hass = harness.hass
    slow = await _setup(harness, flag="off")  # condition met
    await _auto_enforce(harness, slow)

    verified = harness.events[EVENT_VERIFIED]
    assert [(v["attempts"], v["forced"]) for v in verified] == [(1, False)]

    _group(hass, "on")  # third-party re-light, call still parked
    await _yield()
    await _release(harness, slow)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 1

    await harness.advance(10_000 + 121)  # past the re-light's own delay
    assert len(harness.calls) == 2
    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [False, False]
    assert hass.states.get(TARGET).state == "off"


async def test_ack_then_conditions_lapse_in_call_stays_verified(harness):
    """Flags are read at RESOLVE time and the cycle resolves AT the ACK: a
    lapse that lands after it (call still parked) does not undo VERIFIED."""
    hass = harness.hass
    slow = await _setup(harness, flag="off")
    await _auto_enforce(harness, slow)
    hass.states.async_set(FLAG, "on")
    await _yield()
    await _release(harness, slow)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]
    assert harness.events[EVENT_CANCELLED] == []
    assert len(harness.calls) == 1


async def test_disable_mid_call_cancels_disabled_before_return(harness):
    """Deaf in-call, rule disabled while the call is parked → the pre-armed
    cycle drops cancelled(disabled) right then; no deadline, no corrective."""
    slow = await _setup(harness, flag="on", ack=False)
    press = await _press(harness, slow)
    harness.hass.async_create_task(
        harness.hass.services.async_call(
            "switch", "turn_off", {"entity_id": harness.rule_switch}
        )
    )
    await _yield()

    assert [(c["reason"], c["forced"]) for c in harness.events[EVENT_CANCELLED]] == [
        ("disabled", True)
    ]
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_VERIFIED] == []
    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert harness.engine._pending_verifications == {}


async def test_offline_mid_call_cancels_target_offline_before_return(harness):
    """Group goes offline while the call is parked → cancelled(target_offline)
    at that event; never VERIFIED, no corrective."""
    slow = await _setup(harness, flag="on", ack=False)
    press = await _press(harness, slow)
    harness.hass.states.async_set(TARGET, "unavailable", MEMBERS)
    await _yield()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["target_offline"]
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_VERIFIED] == []


async def test_failed_call_releases_pre_arm_silently(harness):
    """A raising call: the pre-arm marker is dropped with no verdict, so the
    status is not left on VERIFYING."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set(TARGET, "on")

    async def _raise(call: ServiceCall) -> None:
        harness.calls.append(call)
        raise HomeAssistantError("boom")

    hass.services.async_register("light", "turn_off", _raise)
    await harness.setup(flags=[{"entity": FLAG, "match_state": "off"}])
    await harness.end_grace()
    await harness.press_test_enforce()

    assert len(harness.calls) == 1
    assert harness.engine._pending_verifications == {}
    assert harness.engine._forced_verifications == set()
    assert TARGET not in harness.engine._verify_sent
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_CANCELLED] == []
    assert _status(harness) == "conditional"


async def test_resolved_in_call_then_failed_call_keeps_verdict(harness):
    """In-call ACK verified, then the call raises: the verdict stands and the
    release is a no-op (the marker is no longer ours)."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set(TARGET, "on")

    async def _ack_then_raise(call: ServiceCall) -> None:
        harness.calls.append(call)
        hass.states.async_set(TARGET, "off")
        raise HomeAssistantError("late failure")

    hass.services.async_register("light", "turn_off", _ack_then_raise)
    await harness.setup(flags=[{"entity": FLAG, "match_state": "off"}])
    await harness.end_grace()
    await harness.press_test_enforce()

    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]
    assert harness.engine._pending_verifications == {}


async def _parked_statuses(harness, slow: _Slow) -> list[str]:
    """Press on a deaf parked call; statuses from the press's ENFORCING up to
    (not including) the release."""
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    during = seen[seen.index("enforcing") :]
    await _release(harness, slow, press)
    return during


async def test_forced_on_suppressed_rule_reads_verifying_in_call(harness):
    """Force bypasses suppression: the in-call window reads the live cycle
    (verifying), not SUPPRESSED (which outranks VERIFYING in the derive)."""
    from tests.test_verify_lifecycle import _suppress

    slow = await _setup(harness, flag="on", ack=False)
    await _suppress(harness)
    assert await _parked_statuses(harness, slow) == ["enforcing", "verifying"]


async def test_forced_during_startup_grace_reads_verifying_in_call(harness):
    """Same for STARTING: a force inside the startup grace is a live cycle."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set("light.dead", "unavailable")
    _group(hass, "off")
    slow = _Slow(harness, ack=False)
    await harness.setup(flags=[{"entity": FLAG, "match_state": "off"}])
    assert await _parked_statuses(harness, slow) == ["enforcing", "verifying"]


async def test_sticky_error_outranks_verifying_in_call(harness):
    """A sticky ERROR stays visible through the in-call window."""
    from custom_components.entity_guard.const import ERROR_THRESHOLD

    hass = harness.hass
    slow = await _setup(harness, flag="on", ack=False)

    async def _raise(call: ServiceCall) -> None:
        raise HomeAssistantError("boom")

    hass.services.async_register("light", "turn_off", _raise)
    _group(hass, "on")
    for _ in range(ERROR_THRESHOLD):
        await harness.press_test_enforce()
    assert _status(harness) == "error"

    slow = _Slow(harness, ack=False)  # re-register the parked handler
    harness.calls.clear()
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    assert seen == ["enforcing", "error"]  # in-call: error, not verifying
    await _release(harness, slow, press)


async def test_member_event_mid_verify_never_repaints_conditional(harness):
    """Deaf call, conditions unmet: a target event while the pre-armed verify
    is pending runs async_evaluate's flags-unmet branch; it must keep VERIFYING
    (not paint CONDITIONAL) until the cycle resolves."""
    slow = await _setup(harness, flag="on", ack=False)
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    assert seen[-1] == "verifying"
    start = seen.index("enforcing")  # skip the pre-press idle paint

    harness.hass.states.async_set(
        TARGET, "on", {**MEMBERS, "brightness": 99}
    )  # attr event
    await _yield()
    assert "conditional" not in seen[start:]
    assert seen[-1] == "verifying"
    await _release(harness, slow, press)


async def test_no_verifying_after_verified_on_in_call_ack(harness):
    """ACK mid-call resolves VERIFIED; from then on the card never shows
    verifying again (the late-verify flicker), only the idle status."""
    slow = await _setup(harness, flag="on")
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    assert len(harness.events[EVENT_VERIFIED]) == 1
    at_verified = len(seen)
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert "verifying" not in seen[at_verified:]
    assert _status(harness) == "conditional"
