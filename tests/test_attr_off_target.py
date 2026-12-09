"""An attribute rule (fixed or follow, numeric or color) never powers an OFF
target on automatically: it skips (light_off for lights, target_off
otherwise) and compliance reads null. A forced press always sends.

"Off" per domain: light / fan = any state but "on"; media_player = off or
standby; climate / water_heater = off.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from homeassistant.core import HomeAssistant, callback

from custom_components.entity_guard.const import (
    EVENT_SKIPPED,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_FIXED_ATTRIBUTE,
)

from .test_rule_engine_follow import _make_config, _make_engine

SRC = "input_number.src"

# (target, attribute, service domain, service, fixed op/threshold/target_value, source value)
CELLS = {
    "light": ("light.t", "brightness", "light", "turn_on", ("gt", 100, 100), "150"),
    "fan": ("fan.t", "percentage", "fan", "set_percentage", ("lt", 30, 30), "50"),
    "media": (
        "media_player.t",
        "volume_level",
        "media_player",
        "volume_set",
        ("lt", 0.3, 0.3),
        "0.5",
    ),
    "climate": (
        "climate.t",
        "temperature",
        "climate",
        "set_temperature",
        ("gt", 22, 22),
        "19",
    ),
    "water_heater": (
        "water_heater.t",
        "temperature",
        "water_heater",
        "set_temperature",
        ("gt", 55, 55),
        "50",
    ),
}
# Attribute value that would trigger the fixed rule (and differ from the source).
TRIGGERING = {"light": 200, "fan": 0, "media": 0.1, "climate": 25, "water_heater": 60}

OFF = [
    ("light", "off", "light_off"),
    ("fan", "off", "target_off"),
    ("media", "off", "target_off"),
    ("media", "standby", "target_off"),
    ("climate", "off", "target_off"),
    ("water_heater", "off", "target_off"),
]
ON = [
    ("light", "on"),
    ("fan", "on"),
    ("media", "idle"),
    ("media", "playing"),
    ("climate", "heat"),
    ("water_heater", "eco"),
]
MODES = [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE]


def _engine(hass, mode, cell):
    target, attr, sdom, svc, (op, thr, val), src = CELLS[cell]
    config = _make_config(
        mode=mode,
        target_entities=[target],
        attribute=attr,
        operator=op if mode == MODE_FIXED_ATTRIBUTE else None,
        threshold=thr if mode == MODE_FIXED_ATTRIBUTE else None,
        target_value=val if mode == MODE_FIXED_ATTRIBUTE else None,
        source_entity=SRC,
    )
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    skipped, service = [], AsyncMock()
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e)))
    hass.services.async_register(sdom, svc, service)
    hass.states.async_set(SRC, src)
    return engine, target, attr, skipped, service


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("cell", "state", "reason"), OFF)
async def test_off_target_is_skipped_not_powered_on(
    hass: HomeAssistant, mode, cell, state, reason
):
    engine, target, attr, skipped, service = _engine(hass, mode, cell)
    # Stale/zero value still published while off (fan percentage 0, …).
    hass.states.async_set(target, state, {attr: TRIGGERING[cell]})

    await engine.async_evaluate(target, hass.states.get(target))
    await hass.async_block_till_done()
    service.assert_not_awaited()
    assert [e.data["reason"] for e in skipped] == [reason]
    assert engine.target_compliance() == {target: None}

    # A forced press always sends, even to an OFF target (maintainer decision).
    await engine.async_test_enforce()
    await hass.async_block_till_done()
    service.assert_awaited_once()
    assert [e.data["reason"] for e in skipped] == [reason]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("cell", "state"), ON)
async def test_on_target_is_enforced(hass: HomeAssistant, mode, cell, state):
    """Control: the same cells act once the target is on (not over-gated)."""
    engine, target, attr, skipped, service = _engine(hass, mode, cell)
    hass.states.async_set(target, state, {attr: TRIGGERING[cell]})

    await engine.async_evaluate(target, hass.states.get(target))
    await hass.async_block_till_done()
    service.assert_awaited_once()
    assert skipped == []
    assert engine.target_compliance() == {target: False}


@pytest.mark.parametrize("state", ["unavailable", "unknown"])
async def test_fixed_numeric_offline_target_is_silent(hass: HomeAssistant, state):
    """A fixed numeric rule leaves an offline target alone (no write, no skip),
    even when it still carries a triggering value."""
    engine, target, attr, skipped, service = _engine(
        hass, MODE_FIXED_ATTRIBUTE, "climate"
    )
    hass.states.async_set(target, state, {attr: 30})

    await engine.async_evaluate(target, hass.states.get(target))
    await hass.async_block_till_done()
    service.assert_not_awaited()
    assert skipped == []


async def test_forced_press_on_offline_fan_still_sends(hass: HomeAssistant):
    """Offline is not "off": no target_off skip. A forced write to an offline
    non-light target still goes out (generic offline skip = follow-up S4)."""
    engine, target, _attr, skipped, service = _engine(hass, MODE_FIXED_ATTRIBUTE, "fan")
    hass.states.async_set(target, "unavailable")

    await engine.async_test_enforce()
    await hass.async_block_till_done()
    service.assert_awaited_once()
    assert [e.data["reason"] for e in skipped] == []


@pytest.mark.parametrize("mode", MODES)
async def test_suppressed_off_target_keeps_failed_outcome(hass: HomeAssistant, mode):
    """While suppressed, an OFF target is skipped, not recovered: its stale
    failed outcome must not be rewritten to ok."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    engine, target, attr, _skipped, service = _engine(hass, mode, "fan")
    engine._state.suppressed_until = dt_util.now() + timedelta(minutes=5)
    engine._state.target_outcomes[target] = {
        "outcome": "failed",
        "reason": "service_call_failed",
        "error": "x",
        "at": dt_util.now(),
    }
    hass.states.async_set(target, "off", {attr: 0})

    await engine.async_evaluate(target, hass.states.get(target))
    await hass.async_block_till_done()
    assert engine._state.target_outcomes[target]["outcome"] == "failed"
    service.assert_not_awaited()


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("cell", "state", "reason"), OFF)
async def test_automatic_enforce_rechecks_off_target(
    hass: HomeAssistant, mode, cell, state, reason
):
    """Automatic (non-forced) enforce re-reads the live target: one that went
    OFF after the decision (e.g. while waiting on the lock) is skipped."""
    engine, target, attr, skipped, service = _engine(hass, mode, cell)
    hass.states.async_set(target, state, {attr: TRIGGERING[cell]})

    await engine._enforce(target)
    await hass.async_block_till_done()
    service.assert_not_awaited()
    assert [e.data["reason"] for e in skipped] == [reason]


def _ha_like_service(hass, target, attr, calls):
    """Mimic HA: a 0 brightness / percentage switches the device off; the
    entity's state write carries the caller's context (entity_service_call)."""

    async def _svc(call):
        calls.append(call.data[attr])
        v = call.data[attr]
        hass.states.async_set(
            target,
            "off" if v <= 0 else "on",
            {} if v <= 0 else {attr: v},
            context=call.context,
        )

    return _svc


async def _follow_zero_then_up(hass, cell):
    """Follow rule; source 0 switches the target off, then the source rises."""
    target, attr, sdom, svc, _, _ = CELLS[cell]
    engine, target, attr, skipped, _ = _engine(hass, MODE_DYNAMIC_ATTRIBUTE, cell)
    calls: list = []
    hass.services.async_register(sdom, svc, _ha_like_service(hass, target, attr, calls))
    hass.states.async_set(target, "on", {attr: 50})
    hass.states.async_set(SRC, "0")
    await engine.async_evaluate(SRC, hass.states.get(SRC))
    await hass.async_block_till_done()
    assert calls == [0] and hass.states.get(target).state == "off"
    # Our own 0 left it off: no mark (off, like any off target), no re-send.
    assert engine.target_compliance() == {target: None}
    await engine.async_evaluate(target, hass.states.get(target))
    await hass.async_block_till_done()
    assert calls == [0]
    return engine, target, skipped, calls


@pytest.mark.parametrize("cell", ["light", "fan"])
async def test_follow_zero_switched_off_target_turns_back_on(hass: HomeAssistant, cell):
    """Source 0 turned the target off (Entity Guard's own write): when the
    source rises again the rule turns it back on — true follow."""
    engine, target, skipped, calls = await _follow_zero_then_up(hass, cell)

    hass.states.async_set(SRC, "60")
    await engine.async_evaluate(SRC, hass.states.get(SRC))
    await hass.async_block_till_done()
    assert calls == [0, 60]
    assert hass.states.get(target).state == "on"
    assert skipped == []


@pytest.mark.parametrize("cell", ["light", "fan"])
async def test_follow_zero_marker_cleared_once_target_on(hass: HomeAssistant, cell):
    """Once the target is on again, a person switching it off is respected:
    the rule waits (light_off / target_off), it does not turn it back on."""
    engine, target, skipped, calls = await _follow_zero_then_up(hass, cell)
    hass.states.async_set(SRC, "60")
    await engine.async_evaluate(SRC, hass.states.get(SRC))
    await hass.async_block_till_done()
    await engine.async_evaluate(target, hass.states.get(target))  # seen on

    hass.states.async_set(target, "off")  # a person switches it off
    await engine.async_evaluate(target, hass.states.get(target))
    hass.states.async_set(SRC, "80")
    await engine.async_evaluate(SRC, hass.states.get(SRC))
    await hass.async_block_till_done()
    assert calls == [0, 60]
    assert hass.states.get(target).state == "off"
    assert {e.data["reason"] for e in skipped} == {
        "light_off" if cell == "light" else "target_off"
    }


async def test_follow_zero_switched_off_target_forced_press_sends(hass: HomeAssistant):
    """The forced-press guard honours the marker too (no target_off skip)."""
    engine, _target, skipped, calls = await _follow_zero_then_up(hass, "fan")
    hass.states.async_set(SRC, "40")  # no event: only the forced press acts

    await engine.async_test_enforce()
    await hass.async_block_till_done()
    assert calls == [0, 40] and skipped == []


async def test_person_switched_off_target_is_not_marked(hass: HomeAssistant):
    """Control: an off target Entity Guard did not switch off still waits."""
    engine, target, attr, skipped, service = _engine(
        hass, MODE_DYNAMIC_ATTRIBUTE, "fan"
    )
    hass.states.async_set(target, "off", {attr: 0})
    hass.states.async_set(SRC, "60")
    await engine.async_evaluate(SRC, hass.states.get(SRC))
    await hass.async_block_till_done()
    service.assert_not_awaited()
    assert [e.data["reason"] for e in skipped] == ["target_off"]


async def _listener_rule(
    hass, cell, *, echo=None, mode=MODE_DYNAMIC_ATTRIBUTE, **overrides
):
    """Real listener path (async_setup): a Follow rule whose service writes
    the target state like HA does — the target's own events reach the engine
    through the state listener, mid-call, exactly as in production."""
    import asyncio

    target, attr, sdom, svc, _, _ = CELLS[cell]
    config = _make_config(
        mode=mode,
        target_entities=[target],
        attribute=attr,
        source_entity=SRC,
        **overrides,
    )
    engine = _make_engine(hass, config)
    calls, skipped = [], []
    # Like HA's Entity: one current context, set by every service call; a
    # later device report is stamped with the LATEST caller's context.
    entity_ctx = [None]

    def later(delay, state, attrs, _ctx):
        hass.loop.call_later(
            delay,
            lambda: hass.states.async_set(target, state, attrs, context=entity_ctx[0]),
        )

    async def _svc(call):
        v = call.data[attr]
        calls.append(v)
        entity_ctx[0] = ctx = call.context
        if v <= 0 and echo == "fade":  # fade reported late: "on" step, then off
            later(0.01, "on", {attr: 20}, ctx)
            later(0.02, "off", {}, ctx)
        elif v <= 0 and echo == "flap" and calls.count(v) == 1:  # first write only
            # off, a stale "on", then off again
            hass.states.async_set(target, "off", {}, context=ctx)
            later(0.01, "on", {attr: 20}, ctx)
            later(0.02, "off", {}, ctx)
        elif v <= 0 and echo == "stuck" and calls.count(v) == 1:
            # first 0 ignored: the device stays on (our context on the write)
            hass.states.async_set(target, "on", {attr: 20}, context=ctx)
        elif v <= 0 and echo == "slow":  # still fading when the next write lands
            later(0.3, "off", {}, ctx)
        elif v > 0 and echo == "failpos" and sum(c > 0 for c in calls) == 1:
            # first positive write dropped by the device: HA already stamped
            # the entity with our context, then the call raises
            raise RuntimeError("device dropped turn_on")
        elif v <= 0:
            off_attrs = {attr: 0} if cell == "fan" else {}
            hass.states.async_set(target, "off", off_attrs, context=ctx)
        else:
            hass.states.async_set(target, "on", {attr: v}, context=ctx)

    hass.services.async_register(sdom, svc, _svc)
    hass.bus.async_listen(
        EVENT_SKIPPED, callback(lambda e: skipped.append(e.data["reason"]))
    )
    hass.states.async_set(target, "on", {attr: 50})
    hass.states.async_set(SRC, "50")
    await engine.async_setup()
    engine._startup_complete = True

    async def settle(seconds=0.05):
        await hass.async_block_till_done()
        await asyncio.sleep(seconds)
        await hass.async_block_till_done()

    await settle()
    return engine, target, calls, skipped, settle


@pytest.mark.parametrize("cell", ["light", "fan"])
async def test_listener_own_zero_write_fires_no_skip(hass: HomeAssistant, cell):
    """Our own 0-write switches the target off mid-call: that off event is not
    a light_off / target_off skip, and the rise turns the target back on."""
    engine, target, calls, skipped, settle = await _listener_rule(hass, cell)
    hass.states.async_set(SRC, "0")
    await settle()
    assert calls == [0] and hass.states.get(target).state == "off"
    assert skipped == []
    assert engine.target_compliance() == {target: None}  # off: no mark

    hass.states.async_set(SRC, "70")
    await settle()
    assert calls == [0, 70] and hass.states.get(target).state == "on"
    assert skipped == []
    await engine.async_unload()


@pytest.mark.parametrize("cell", ["light", "fan"])
async def test_listener_failed_positive_write_keeps_own_off(hass: HomeAssistant, cell):
    """Entity Guard switched the target off (source 0); its first turn-back-on
    write fails (the device drops it). The target is still off by us, so the
    next source tick turns it on instead of waiting for a person."""
    engine, target, calls, skipped, settle = await _listener_rule(
        hass, cell, echo="failpos"
    )
    hass.states.async_set(SRC, "0")
    await settle()
    assert hass.states.get(target).state == "off"

    hass.states.async_set(SRC, "50")  # write fails
    await settle()
    assert calls[-1] == 50 and hass.states.get(target).state == "off"

    hass.states.async_set(SRC, "60")
    await settle()
    assert calls[-1] == 60 and hass.states.get(target).state == "on"
    assert "light_off" not in skipped and "target_off" not in skipped
    await engine.async_unload()


async def test_listener_late_on_echo_of_zero_write_keeps_marker(hass: HomeAssistant):
    """A device reporting "on" while it fades to 0 is not a person turning it
    on: with debounce, the target still comes back on when the source rises."""
    engine, target, calls, skipped, settle = await _listener_rule(
        hass, "light", echo="fade", debounce_enabled=True, debounce_seconds=1
    )
    hass.states.async_set(SRC, "0")
    await settle()
    assert hass.states.get(target).state == "off"
    await settle(1.2)  # past the debounce cooldown

    hass.states.async_set(SRC, "70")
    await settle()
    assert hass.states.get(target).state == "on"
    assert calls[-1] == 70 and "light_off" not in skipped
    await engine.async_unload()


@pytest.mark.parametrize("failure", ["raises", "times_out"])
async def test_listener_failed_zero_write_then_person_off_is_respected(
    hass: HomeAssistant, failure
):
    """A 0-write that raised or timed out left the target on; a person's
    later off (their own context) is respected — no turn-back-on."""
    import asyncio
    from unittest.mock import patch

    engine, target, calls, skipped, settle = await _listener_rule(hass, "fan")

    async def _boom(call):
        if failure == "times_out":
            await asyncio.sleep(1)
        raise RuntimeError("device offline")

    hass.services.async_register("fan", "set_percentage", _boom)
    with patch(
        "custom_components.entity_guard.rule_engine.ENFORCE_TIMEOUT_SECONDS", 0.05
    ):
        hass.states.async_set(SRC, "0")
        await settle(0.2)
    hass.services.async_register(
        "fan", "set_percentage", _ha_like_service(hass, target, "percentage", calls)
    )
    hass.states.async_set(target, "off", {"percentage": 0})  # a person
    hass.states.async_set(SRC, "60")
    await settle()
    assert calls == [] and hass.states.get(target).state == "off"
    assert skipped[-1] == "target_off"
    await engine.async_unload()


@pytest.mark.parametrize(
    ("cell", "value"), [("media", "0"), ("light", "40")], ids=["volume-0", "nonzero"]
)
async def test_only_zero_brightness_or_percentage_marks(
    hass: HomeAssistant, cell, value
):
    """Volume 0 or a non-zero write does not mark: a person switching the
    target off afterwards is respected (skip, no call)."""
    engine, target, attr, _skipped, service = _engine(
        hass, MODE_DYNAMIC_ATTRIBUTE, cell
    )
    hass.states.async_set(target, "on" if cell == "light" else "playing", {attr: 0.5})
    hass.states.async_set(SRC, value)
    await engine.async_evaluate(target, hass.states.get(target))
    await hass.async_block_till_done()
    service.assert_awaited_once()

    hass.states.async_set(target, "off")
    hass.states.async_set(SRC, "0.7" if cell == "media" else "90")
    await engine.async_evaluate(SRC, hass.states.get(SRC))
    await hass.async_block_till_done()
    service.assert_awaited_once()


@pytest.mark.parametrize("debounce", [False, True])
async def test_listener_flapping_report_of_own_zero_still_ours(
    hass: HomeAssistant, debounce
):
    """Device reports off, a stale "on", then off — all under our context: the
    off is still ours, no skip fires, and the rise turns the target back on
    (with or without debounce)."""
    engine, target, calls, skipped, settle = await _listener_rule(
        hass,
        "light",
        echo="flap",
        **({"debounce_enabled": True, "debounce_seconds": 1} if debounce else {}),
    )
    hass.states.async_set(SRC, "0")
    await settle(0.1)
    assert hass.states.get(target).state == "off"
    assert "light_off" not in skipped
    await settle(1.2 if debounce else 0.05)

    hass.states.async_set(SRC, "70")
    await settle()
    assert calls[-1] == 70 and hass.states.get(target).state == "on"
    assert "light_off" not in skipped
    await engine.async_unload()


async def test_listener_stale_off_after_newer_write_waits(hass: HomeAssistant):
    """Source dips to 0 and back before the device reported off: the late off
    carries the newer (non-zero) write's context, so it is not ours — the
    rule waits like for a person's off (documented limit)."""
    engine, target, _calls, skipped, settle = await _listener_rule(
        hass, "light", echo="slow"
    )
    hass.states.async_set(SRC, "0")
    await settle(0.05)
    hass.states.async_set(SRC, "60")
    await settle(0.5)  # the slow "off" of the 0-write lands after the 60
    assert hass.states.get(target).state == "off"
    assert skipped[-1] == "light_off"
    await engine.async_unload()


async def test_listener_person_off_inside_context_window_is_respected(
    hass: HomeAssistant,
):
    """A wall-switch off pushed within HA's 5 s context window of a NON-zero
    write carries our context — it is still a person's off: the rise does not
    turn it back on."""
    engine, target, calls, skipped, settle = await _listener_rule(hass, "light")
    hass.states.async_set(SRC, "40")
    await settle()
    ctx = hass.states.get(target).context  # our 40-write's context
    hass.states.async_set(target, "off", {}, context=ctx)  # device push <5 s
    await settle()
    hass.states.async_set(SRC, "90")
    await settle()
    assert calls == [40] and hass.states.get(target).state == "off"
    assert skipped[-1] == "light_off"
    await engine.async_unload()


async def test_listener_negative_source_is_our_own_off(hass: HomeAssistant):
    """HA clamps a negative brightness to 0 (light off): still our own off,
    so a rise turns the light back on."""
    engine, target, calls, skipped, settle = await _listener_rule(hass, "light")
    hass.states.async_set(SRC, "-10")
    await settle()
    assert hass.states.get(target).state == "off" and skipped == []
    hass.states.async_set(SRC, "70")
    await settle()
    assert calls[-1] == 70 and hass.states.get(target).state == "on"
    await engine.async_unload()


async def test_listener_device_staying_on_after_our_zero_is_resent(
    hass: HomeAssistant,
):
    """Our context on an ON state is not "switched off by us": a device that
    stayed on after the 0-write is still a violation and gets the 0 again."""
    engine, target, calls, skipped, settle = await _listener_rule(
        hass, "light", echo="stuck"
    )
    hass.states.async_set(SRC, "0")
    await settle(0.1)
    assert calls == [0, 0] and hass.states.get(target).state == "off"
    assert skipped == []
    await engine.async_unload()


@pytest.mark.parametrize("cell", ["light", "fan"])
async def test_listener_forced_zero_on_own_off_keeps_ownership(
    hass: HomeAssistant, cell
):
    """A forced press re-sending 0 to a target we already switched off leaves
    HA's unchanged state (and its context) alone: still ours, so the rise turns
    it back on."""
    engine, target, calls, skipped, settle = await _listener_rule(hass, cell)
    hass.states.async_set(SRC, "0")
    await settle()
    await engine.async_test_enforce()  # source still 0
    await settle()
    assert calls == [0, 0] and hass.states.get(target).state == "off"

    hass.states.async_set(SRC, "60")
    await settle()
    assert calls[-1] == 60 and hass.states.get(target).state == "on"
    assert skipped == []
    await engine.async_unload()


async def test_listener_fixed_rule_own_zero_fires_no_skip(hass: HomeAssistant):
    """A fixed brightness rule whose target_value is 0 switches the light off:
    its own write is not a light_off skip."""
    engine, target, calls, skipped, settle = await _listener_rule(
        hass,
        "light",
        mode=MODE_FIXED_ATTRIBUTE,
        operator="gt",
        threshold=100,
        target_value=0,
    )
    hass.states.async_set(target, "on", {"brightness": 200})  # a person
    await settle()
    assert calls == [0] and hass.states.get(target).state == "off"
    hass.states.async_set(SRC, "1")  # unrelated churn: no re-check skip spam
    engine._sweep_targets()  # every target re-checked
    await settle()
    assert skipped == []
    await engine.async_unload()


async def test_automatic_enforce_on_target_gone_offline_is_not_target_off(
    hass: HomeAssistant,
):
    """Offline is not "off": a target that went unavailable between the
    decision and the enforce gets no target_off skip (offline handling is
    unchanged: the command goes out)."""
    engine, target, _attr, skipped, service = _engine(hass, MODE_FIXED_ATTRIBUTE, "fan")
    hass.states.async_set(target, "unavailable")

    await engine._enforce(target)
    await hass.async_block_till_done()
    service.assert_awaited_once()
    assert skipped == []
