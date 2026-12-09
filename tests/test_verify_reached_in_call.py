"""A slow enforce call: the in-call ACK is kept, judged after ENFORCED.

Prod v0.6.0-beta1 ("All Lights OFF"): a light GROUP whose blocking turn_off
only returns once a dead member's integration gives up (~13 s). The verify
armed only at the call's return: the in-call ACK was lost, the card showed
ENFORCING -> CONDITIONAL -> VERIFYING, and the late-armed cycle judged an
automation's later re-light -> a forced corrective that bypassed the rule's
conditions and delay.

Contract (Italo): verify is always AFTER enforced. The initial enforce pre-arms
a timer-less verify slot before the await; an in-call target report of desired
sets a sticky "reached" bit, nothing is judged in-call. The status stays
ENFORCING for the whole call. At the call's return: EVENT_ENFORCED, then the
normal judgement on LIVE state — a drop reason first (BEHAVIOR §4 order; forced
bypasses suppressed / flags_unmet) → cancelled(reason), else reached (the bit or
the live re-read) → VERIFIED attempts 1, with no deadline and no corrective; else
VERIFYING + the ~5 s deadline from the return. A failed / timed-out call
discards the slot: only skipped fires.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.entity_guard import rule_engine
from custom_components.entity_guard.const import (
    ENFORCE_TIMEOUT_SECONDS,
    EVENT_SKIPPED,
    VERIFY_DELAY_SECONDS,
)
from tests import test_verify_lifecycle as _vl
from tests.test_verify_lifecycle import (
    EVENT_CANCELLED,
    EVENT_ENFORCED,
    EVENT_VERIFIED,
    TARGET,
    _status_recorder,
    _suppress,
)

harness = _vl.harness  # reuse the real-integration harness fixture

FLAG = "input_boolean.anyone_home"
MEMBERS = {"entity_id": ["light.lamp", "light.dead"]}
BOUND = 5  # s: a parked wait that regresses fails fast instead of hanging
_PARKED: list[asyncio.Event] = []


@pytest.fixture(autouse=True)
async def _release_parked(harness):
    """Release every parked handler BEFORE the harness tears down, so a failed
    assertion mid-park fails fast instead of waiting out ENFORCE_TIMEOUT."""
    yield
    for release in _PARKED:
        release.set()
    _PARKED.clear()
    await asyncio.sleep(0)


async def _yield() -> None:
    # Not block_till_done: it would wait on the parked service call.
    for _ in range(20):
        await asyncio.sleep(0)


def _group(hass, state: str, **attrs: Any) -> None:
    hass.states.async_set("light.lamp", state)
    hass.states.async_set(TARGET, state, {**MEMBERS, **attrs})


def _fan_out_off(hass) -> None:
    """The real group turn_off sequence: brightness steps, then off."""
    _group(hass, "on", brightness=100)
    _group(hass, "on", brightness=50)
    _group(hass, "off")


def _plain_ack(hass) -> None:
    hass.states.async_set(TARGET, "off")


class _Slow:
    """light.turn_off: the FIRST call runs `in_call(hass)` (default: the group
    fan-out to off), then parks until released and returns or raises; later
    calls comply in-call and return at once."""

    def __init__(self, harness, *, in_call=_fan_out_off, raise_on_release=None):
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        _PARKED.append(self.release)
        hass = harness.hass

        async def _turn_off(call: ServiceCall) -> None:
            harness.calls.append(call)
            if len(harness.calls) > 1:
                _group(hass, "off")
                return
            if in_call is not None:
                in_call(hass)
            self.entered.set()
            await self.release.wait()
            if raise_on_release is not None:
                raise raise_on_release

        hass.services.async_register("light", "turn_off", _turn_off)


class _Order:
    """Every EG verdict-bearing event, in bus order."""

    def __init__(self, hass) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []
        for ev in (EVENT_ENFORCED, EVENT_VERIFIED, EVENT_CANCELLED, EVENT_SKIPPED):
            hass.bus.async_listen(
                ev, callback(lambda e, ev=ev: self.seen.append((ev, dict(e.data))))
            )

    @property
    def names(self) -> list[str]:
        return [n for n, _ in self.seen]


async def _setup(harness, *, flag: str, members: bool = True, **slow_kw) -> _Slow:
    """Rule 'on → off' with condition FLAG=off, delay 120, verify on."""
    hass = harness.hass
    hass.states.async_set(FLAG, flag)
    hass.states.async_set("light.dead", "unavailable")
    if members:
        _group(hass, "off")
    else:
        hass.states.async_set(TARGET, "off")
    slow = _Slow(harness, **slow_kw)
    await harness.setup(
        flags=[{"entity": FLAG, "match_state": "off"}], delay_seconds=120
    )
    await harness.end_grace()
    return slow


async def _parked(slow: _Slow) -> None:
    await asyncio.wait_for(slow.entered.wait(), BOUND)
    await _yield()


async def _press(harness, slow: _Slow, *, members: bool = True) -> asyncio.Task:
    """Light the target, press Test enforce, return once the call is parked."""
    hass = harness.hass
    if members:
        _group(hass, "on")
    else:
        hass.states.async_set(TARGET, "on")
    await harness.settle()
    press = hass.async_create_task(
        hass.services.async_call(
            "button",
            "press",
            {"entity_id": harness.test_enforce_button},
            blocking=True,
        )
    )
    await _parked(slow)
    return press


async def _auto_enforce(harness, slow: _Slow) -> None:
    """Conditions met: light the group → automatic enforce after the 120 s
    delay; return once the call is parked (time fired WITHOUT settle)."""
    _group(harness.hass, "on")
    async_fire_time_changed(harness.hass, dt_util.utcnow() + timedelta(seconds=10_000))
    await _parked(slow)


async def _release(harness, slow: _Slow, press: asyncio.Task | None = None) -> None:
    slow.release.set()
    if press is not None:
        await asyncio.wait_for(press, BOUND)
    await harness.settle()


def _status(harness) -> str:
    eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    return harness.hass.states.get(eid).state


def _active(harness) -> str:
    eid = harness.entity("binary_sensor", "active", harness.rule_entry.entry_id)
    return harness.hass.states.get(eid).state


def _from_press(seen: list[str]) -> list[str]:
    return seen[seen.index("enforcing") :]


# ---------------------------------------------------------------------------
# Resolved in-call: enforcing for the whole call → ENFORCED → verdict
# ---------------------------------------------------------------------------


async def test_prod_shape_forced_slow_group_verified_after_enforced(harness):
    """Forced, conditions unmet, slow group: the real fan-out while parked, an
    automation re-light at +3 s, then the return. ENFORCING the whole call
    (never conditional, never verifying), _active on; at the return ENFORCED
    then VERIFIED(attempts 1, forced); one call, no corrective."""
    hass = harness.hass
    slow = await _setup(harness, flag="on")  # condition unmet
    order = _Order(hass)
    seen = _status_recorder(harness)
    press = await _press(harness, slow)

    assert order.names == []  # nothing verify-related (nor enforced) in-call
    assert _active(harness) == "on"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    _group(hass, "on")  # automation re-lights, call still parked
    await _yield()
    assert set(_from_press(seen)) == {"enforcing"}
    assert _active(harness) == "on"
    assert order.names == []

    await _release(harness, slow, press)
    assert order.names == [EVENT_ENFORCED, EVENT_VERIFIED]
    verified = order.seen[1][1]
    assert (verified["attempts"], verified["forced"]) == (1, True)

    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 1  # no corrective for the re-light
    assert order.names == [EVENT_ENFORCED, EVENT_VERIFIED]
    statuses = _from_press(seen)
    assert "verifying" not in statuses
    assert statuses[-1] == "conditional"
    assert "conditional" not in statuses[:-1]
    assert _active(harness) == "off"
    assert harness.engine._pending_verifications == {}
    assert harness.engine._in_call == {}


async def test_target_event_mid_verify_never_repaints_conditional(harness):
    """Deaf in-call, conditions unmet: a group attribute event mid-call runs
    the flags-unmet evaluate branch; the status stays ENFORCING."""
    slow = await _setup(harness, flag="on", in_call=None)
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    harness.hass.states.async_set(TARGET, "on", {**MEMBERS, "brightness": 99})
    await _yield()
    assert set(_from_press(seen)) == {"enforcing"}
    await _release(harness, slow, press)


async def test_automatic_in_call_ack_verified_after_enforced_relight_per_rule(
    harness,
):
    """Conditions met: in-call ACK → ENFORCED then VERIFIED(1, forced false) at
    the return; the re-light is a NEW trigger, enforced per the rule after its
    own 120 s delay, not by a corrective of the old cycle."""
    hass = harness.hass
    slow = await _setup(harness, flag="off")  # condition met
    order = _Order(hass)
    await _auto_enforce(harness, slow)
    _group(hass, "on")  # third-party re-light, call still parked
    await _yield()
    assert order.names == []
    await _release(harness, slow)

    assert order.names == [EVENT_ENFORCED, EVENT_VERIFIED]
    assert (order.seen[1][1]["attempts"], order.seen[1][1]["forced"]) == (1, False)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 1

    await harness.advance(10_000 + 121)  # past the re-light's own delay
    assert len(harness.calls) == 2
    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [False, False]
    assert hass.states.get(TARGET).state == "off"


async def test_automatic_obey_then_lapse_in_call_cancelled(harness):
    """Judged at the return on live state: obey, then the conditions lapse
    in-call → the drop reason outranks the reach → cancelled(flags_unmet)."""
    hass = harness.hass
    slow = await _setup(harness, flag="off")
    order = _Order(hass)
    await _auto_enforce(harness, slow)
    hass.states.async_set(FLAG, "on")
    await _yield()
    await _release(harness, slow)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_ENFORCED, EVENT_CANCELLED]
    assert order.seen[1][1]["reason"] == "flags_unmet"
    assert len(harness.calls) == 1


async def test_forced_obey_then_lapse_in_call_verified(harness):
    """Forced bypasses flags_unmet: obey, then the conditions lapse in-call →
    VERIFIED(forced) at the return."""
    hass = harness.hass
    slow = await _setup(harness, flag="off")  # met at the press
    order = _Order(hass)
    press = await _press(harness, slow)
    hass.states.async_set(FLAG, "on")
    await _yield()
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_ENFORCED, EVENT_VERIFIED]
    assert order.seen[1][1]["forced"] is True
    assert len(harness.calls) == 1


async def test_lapse_then_obey_in_call_cancelled(harness):
    """Conditions lapse, THEN the target obeys in-call → reached-but-dropped:
    ENFORCED then cancelled(flags_unmet) at the return; no deadline."""

    def _lapse_then_obey(h) -> None:
        h.states.async_set(FLAG, "on")
        _group(h, "off")

    slow = await _setup(harness, flag="off", in_call=_lapse_then_obey)
    order = _Order(harness.hass)
    await _auto_enforce(harness, slow)
    await _release(harness, slow)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_ENFORCED, EVENT_CANCELLED]
    assert order.seen[1][1]["reason"] == "flags_unmet"
    assert len(harness.calls) == 1


async def test_obey_then_disable_mid_call_enforced_then_cancelled(harness):
    """Target obeys in-call, THEN the rule is disabled, call succeeds → the
    drop reason outranks the reach (BEHAVIOR §4): ENFORCED then
    cancelled(disabled, forced) at the return — never VERIFIED."""
    hass = harness.hass
    slow = await _setup(harness, flag="on")
    order = _Order(hass)
    press = await _press(harness, slow)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    await _yield()
    assert order.names == []
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_ENFORCED, EVENT_CANCELLED]
    assert (order.seen[1][1]["reason"], order.seen[1][1]["forced"]) == (
        "disabled",
        True,
    )
    assert len(harness.calls) == 1
    assert _status(harness) == "disabled"


async def test_offline_mid_call_still_offline_at_return_cancelled(harness):
    """Group goes offline while parked and is still offline at the return →
    ENFORCED then cancelled(target_offline); never VERIFIED, no corrective."""

    def _offline(h) -> None:
        h.states.async_set(TARGET, "unavailable", MEMBERS)

    slow = await _setup(harness, flag="on", in_call=_offline)
    order = _Order(harness.hass)
    press = await _press(harness, slow)
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_ENFORCED, EVENT_CANCELLED]
    assert order.seen[1][1]["reason"] == "target_offline"
    assert len(harness.calls) == 1


async def test_offline_mid_call_back_and_reached_at_return_verified(harness):
    """Offline mid-call, then back online at desired before the return →
    judged on live state → ENFORCED then VERIFIED."""

    def _blip(h) -> None:
        h.states.async_set(TARGET, "unavailable", MEMBERS)
        _group(h, "off")

    slow = await _setup(harness, flag="on", in_call=_blip)
    order = _Order(harness.hass)
    press = await _press(harness, slow)
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_ENFORCED, EVENT_VERIFIED]
    assert len(harness.calls) == 1


# ---------------------------------------------------------------------------
# Failed command: only skipped fires — the recorded verdict is discarded
# ---------------------------------------------------------------------------


async def test_ack_then_raise_only_skipped(harness):
    """ACK in-call, then the call raises (plain target) → only
    skipped(service_call_failed): no verified, no cancelled."""
    slow = await _setup(
        harness,
        flag="on",
        members=False,
        in_call=_plain_ack,
        raise_on_release=HomeAssistantError("x"),
    )
    order = _Order(harness.hass)
    press = await _press(harness, slow, members=False)
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_SKIPPED]
    assert order.seen[0][1]["reason"] == "service_call_failed"
    assert harness.engine._in_call == {}
    assert harness.engine._pending_verifications == {}


async def test_group_ack_then_raise_member_unavailable_only_skipped(harness):
    """Group ACK in-call, then the dead member raises → the reclassified
    skipped(member_unavailable) is the only event."""
    slow = await _setup(harness, flag="on", raise_on_release=HomeAssistantError("x"))
    order = _Order(harness.hass)
    press = await _press(harness, slow)
    await _release(harness, slow, press)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert order.names == [EVENT_SKIPPED]
    assert order.seen[0][1]["reason"] == "member_unavailable"


async def test_ack_then_timeout_only_skipped(harness):
    """ACK in-call, then the call times out → only skipped."""
    slow = await _setup(harness, flag="on", members=False, in_call=_plain_ack)
    order = _Order(harness.hass)
    press = await _press(harness, slow, members=False)
    async_fire_time_changed(
        harness.hass,
        dt_util.utcnow() + timedelta(seconds=ENFORCE_TIMEOUT_SECONDS + 1),
    )
    await asyncio.wait_for(press, BOUND)
    await harness.settle()

    assert order.names == [EVENT_SKIPPED]
    assert "timed out" in order.seen[0][1]["error"]
    assert harness.engine._in_call == {}
    slow.release.set()


async def test_disable_mid_call_then_fail_only_skipped(harness):
    """Disabled while parked, then the call raises → only skipped."""
    hass = harness.hass
    slow = await _setup(
        harness,
        flag="on",
        members=False,
        in_call=None,
        raise_on_release=HomeAssistantError("x"),
    )
    order = _Order(hass)
    press = await _press(harness, slow, members=False)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    await _release(harness, slow, press)

    assert order.names == [EVENT_SKIPPED]


async def test_unload_mid_call_emits_nothing(harness):
    """Entry unloaded while the call is parked → no verdict at the return."""
    slow = await _setup(harness, flag="on")
    order = _Order(harness.hass)
    press = await _press(harness, slow)
    await harness.hass.config_entries.async_unload(harness.rule_entry.entry_id)
    await _release(harness, slow, press)

    assert EVENT_VERIFIED not in order.names
    assert EVENT_CANCELLED not in order.names


# ---------------------------------------------------------------------------
# Unresolved in-call: VERIFYING + deadline only from the return
# ---------------------------------------------------------------------------


async def test_no_in_call_ack_deadline_starts_at_return(harness):
    """Deaf target, slow call: no deadline and no corrective while in flight
    (even past 5 s); at the return ENFORCED, then VERIFYING + the deadline."""
    slow = await _setup(harness, flag="on", in_call=None)
    arms: list[bool] = []
    real = rule_engine.async_call_later

    def _spy(hass, delay, job):
        if delay == VERIFY_DELAY_SECONDS:
            arms.append(slow.release.is_set())
        return real(hass, delay, job)

    with patch.object(rule_engine, "async_call_later", _spy):
        seen = _status_recorder(harness)
        press = await _press(harness, slow)
        # Past the 5 s deadline, under ENFORCE_TIMEOUT_SECONDS.
        async_fire_time_changed(harness.hass, dt_util.utcnow() + timedelta(seconds=20))
        await _yield()
        assert len(harness.calls) == 1
        assert arms == []
        assert set(_from_press(seen)) == {"enforcing"}
        await _release(harness, slow, press)
        assert arms == [True]
        assert _status(harness) == "verifying"
        await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert len(harness.calls) == 2  # deadline → one corrective (it complies)
    verified = harness.events[EVENT_VERIFIED]
    assert [(v["attempts"], v["forced"]) for v in verified] == [(2, True)]


async def test_forced_on_suppressed_rule_reads_enforcing_in_call(harness):
    """Force bypasses suppression: an in-call event keeps ENFORCING (the
    in-flight rank outranks SUPPRESSED)."""
    slow = await _setup(harness, flag="on", in_call=None)
    await _suppress(harness)
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    harness.hass.states.async_set(TARGET, "on", {**MEMBERS, "brightness": 7})
    await _yield()
    assert set(_from_press(seen)) == {"enforcing"}
    await _release(harness, slow, press)


async def test_forced_during_startup_grace_reads_enforcing_in_call(harness):
    """Same for STARTING: a force inside the grace is ENFORCING in-call."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set("light.dead", "unavailable")
    _group(hass, "off")
    slow = _Slow(harness, in_call=None)
    await harness.setup(flags=[{"entity": FLAG, "match_state": "off"}])
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    _group(hass, "on", brightness=7)
    await _yield()
    assert set(_from_press(seen)) == {"enforcing"}
    await _release(harness, slow, press)


async def test_failed_call_releases_pre_arm_silently(harness):
    """A raising call: no orphan marker / forced bit / count, status not left
    on VERIFYING or ENFORCING."""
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
    engine = harness.engine
    assert engine._pending_verifications == {}
    assert engine._forced_verifications == set()
    assert engine._in_call == {}
    assert engine._in_flight == set()
    assert TARGET not in engine._verify_sent
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_CANCELLED] == []
    assert _status(harness) == "conditional"


# ---------------------------------------------------------------------------
# Review batch: indeterminate follow reach, mid-window paint, grace derive,
# streak reset, silent-target lapse
# ---------------------------------------------------------------------------


async def test_follow_source_blip_in_call_sets_no_reach(harness):
    """Follow rule, turn_on in flight, device ignores it; the SOURCE blips
    offline and the target ticks (still off) during the blip. "Not triggered"
    there means desired is unknown, not reached → no bit: at the return the
    target is off with desired on → no VERIFIED, deadline + corrective."""
    from tests.test_verify_lifecycle import FOLLOW_RULE, SOURCE

    hass = harness.hass
    hass.states.async_set(SOURCE, "on")
    hass.states.async_set(TARGET, "off")
    entered, release = asyncio.Event(), asyncio.Event()
    _PARKED.append(release)

    async def _turn_on(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) > 1:
            hass.states.async_set(TARGET, "on")
            return
        hass.states.async_set(SOURCE, "unavailable")
        hass.states.async_set(TARGET, "off", {"brightness": 0})  # tick, still off
        hass.states.async_set(SOURCE, "on")
        entered.set()
        await release.wait()

    hass.services.async_register("light", "turn_on", _turn_on)
    await harness.setup(**FOLLOW_RULE)
    order = _Order(hass)
    press = hass.async_create_task(
        hass.services.async_call(
            "button",
            "press",
            {"entity_id": harness.test_enforce_button},
            blocking=True,
        )
    )
    await asyncio.wait_for(entered.wait(), BOUND)
    await _yield()
    release.set()
    await asyncio.wait_for(press, BOUND)
    await harness.settle()

    assert order.names == [EVENT_ENFORCED]  # no false VERIFIED at the return
    assert TARGET in harness.engine._pending_verifications  # deadline armed
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 2  # corrective
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [2]


async def test_target_event_after_return_keeps_verifying_not_conditional(harness):
    """Forced press, conditions unmet, deaf target: after the return the
    cycle is VERIFYING (deadline armed); a target attribute event then runs
    async_evaluate's flags-unmet branch → still VERIFYING, not CONDITIONAL."""
    slow = await _setup(harness, flag="on", in_call=None)
    press = await _press(harness, slow)
    await _release(harness, slow, press)
    assert _status(harness) == "verifying"
    assert TARGET in harness.engine._pending_verifications

    harness.hass.states.async_set(TARGET, "on", {**MEMBERS, "brightness": 42})
    await harness.settle()
    assert _status(harness) == "verifying"


async def test_derive_mid_call_during_grace_reads_enforcing(harness):
    """A real derive mid-call inside the startup grace (a suppress lands while
    the forced call is parked) → ENFORCING: the in-flight rank outranks
    STARTING (and SUPPRESSED)."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set("light.dead", "unavailable")
    _group(hass, "off")
    slow = _Slow(harness, in_call=None)
    await harness.setup(flags=[{"entity": FLAG, "match_state": "off"}])
    assert _status(harness) == "starting"
    seen = _status_recorder(harness)
    press = await _press(harness, slow)
    # A suppress lands while the call is parked: its derive runs mid-call. Not
    # _suppress(): its settle would wait out the parked call.
    await hass.services.async_call(
        "entity_guard",
        "suppress",
        {"rule_id": "verify-lifecycle-uuid", "duration_minutes": 5},
        blocking=True,
    )
    await _yield()
    assert seen[-1] == "enforcing"
    assert set(_from_press(seen)) == {"enforcing"}
    await _release(harness, slow, press)


async def test_in_call_target_report_resets_self_heal_streak(harness):
    """A real target state event mid-call clears the self-heal streak (the
    target moved, so it is reachable), same as the post-call event path."""
    slow = await _setup(harness, flag="on", in_call=None)
    press = await _press(harness, slow)
    harness.engine._consecutive_exhaustions[TARGET] = 2  # seeded streak
    harness.hass.states.async_set(TARGET, "on", {**MEMBERS, "brightness": 3})
    await _yield()
    assert TARGET not in harness.engine._consecutive_exhaustions
    await _release(harness, slow, press)


async def test_automatic_lapse_in_call_silent_target_cancelled_at_return(harness):
    """Automatic cycle, the condition lapses in-call, target silent →
    cancelled(flags_unmet) right after ENFORCED at the return, not at the
    deadline; no corrective."""

    def _lapse(h) -> None:
        h.states.async_set(FLAG, "on")

    slow = await _setup(harness, flag="off", in_call=_lapse)
    order = _Order(harness.hass)
    await _auto_enforce(harness, slow)
    await _release(harness, slow)

    assert order.names == [EVENT_ENFORCED, EVENT_CANCELLED]  # before any advance
    assert order.seen[1][1]["reason"] == "flags_unmet"
    assert harness.engine._pending_verifications == {}
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.calls) == 1
