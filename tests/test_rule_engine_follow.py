"""Tests for RuleEngine dynamic modes (MODE_DYNAMIC_STATE + MODE_DYNAMIC_ATTRIBUTE).

Dynamic modes mirror the fixed-mode enforcement path exactly, except the target
value is read live from a source entity instead of from config:
- dynamic_state: target on/off mirrors (or inverts) the source's on/off.
- dynamic_attribute: a target attribute mirrors a live source value (the source's
  state, or one of its attributes).
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from custom_components.entity_guard.const import (
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    EVENT_ENFORCED,
    EVENT_SKIPPED,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
    SOURCE_VALUE_FROM_ATTRIBUTE,
    SOURCE_VALUE_FROM_STATE,
    STATUS_CONDITIONAL,
    STATUS_PENDING,
    STATUS_SUPPRESSED,
)
from custom_components.entity_guard.models import Flag, RuleConfig
from custom_components.entity_guard.rule_engine import (
    RuleEngine,
    _value_is_on,
    signal_for_rule,
)
from custom_components.entity_guard.storage import EntityGuardStore


def _make_config(**overrides) -> RuleConfig:
    defaults = {
        "name": "Dynamic Rule",
        "unique_id": "dyn-uid",
        "target_entities": ["light.hallway"],
        "mode": MODE_DYNAMIC_STATE,
        "trigger_states": [],
        "target_state": "off",
        "delay_seconds": 0,
        "attribute": None,
        "operator": None,
        "threshold": None,
        "target_value": None,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
        "source_entity": "binary_sensor.motion",
        "follow_invert": False,
        "source_value_from": SOURCE_VALUE_FROM_STATE,
        "source_attribute": None,
    }
    defaults.update(overrides)
    return RuleConfig(**defaults)


def _make_attr_config(**overrides) -> RuleConfig:
    """Config helper for dynamic_attribute: target attribute = brightness."""
    base = {
        "name": "Dynamic Attr Rule",
        "unique_id": "dyn-attr-uid",
        "mode": MODE_DYNAMIC_ATTRIBUTE,
        "attribute": "brightness",
        "source_value_from": SOURCE_VALUE_FROM_STATE,
        "source_attribute": None,
    }
    base.update(overrides)
    return _make_config(**base)


def _make_engine(hass, config=None, master=True) -> RuleEngine:
    config = config or _make_config()
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.set_rule_state.return_value = None
    store.runtime_to_blob = EntityGuardStore.runtime_to_blob
    store.blob_to_runtime = EntityGuardStore.blob_to_runtime
    return RuleEngine(hass, config, store, lambda: master)


def _collect_turn_on_off(hass):
    """Register homeassistant + light turn_on/off capture; return calls list."""
    calls = []

    async def _rec(call):
        calls.append(call)

    for domain in ("homeassistant", "light", "switch"):
        hass.services.async_register(domain, "turn_on", _rec)
        hass.services.async_register(domain, "turn_off", _rec)
    return calls


def _collect_light_turn_on(hass):
    """Register light.turn_on capture (dynamic_attribute writes brightness)."""
    calls = []

    async def _rec(call):
        calls.append(call)

    hass.services.async_register("light", "turn_on", _rec)
    return calls


def _state_obj(state_str, attributes=None):
    s = MagicMock()
    s.state = state_str
    s.attributes = attributes or {}
    return s


# ===========================================================================
# dynamic_state
# ===========================================================================


# ---------------------------------------------------------------------------
# _follow_desired_on normalizer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "src_state,invert,expected",
    [
        ("on", False, True),
        ("off", False, False),
        ("home", False, True),
        ("not_home", False, False),
        ("open", False, True),
        ("playing", False, True),
        ("paused", False, False),  # ambiguous pinned off
        ("idle", False, False),
        ("docked", False, False),
        ("on", True, False),  # invert
        ("off", True, True),  # invert
        ("", False, False),  # live empty string -> off (not offline)
    ],
)
async def test_follow_desired_on_normalizer(hass, src_state, invert, expected):
    config = _make_config(follow_invert=invert)
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", src_state)
    assert engine._follow_desired_on() is expected


async def test_follow_desired_on_offline_returns_none(hass):
    engine = _make_engine(hass)
    hass.states.async_set("binary_sensor.motion", "unavailable")
    assert engine._follow_desired_on() is None
    hass.states.async_set("binary_sensor.motion", "unknown")
    assert engine._follow_desired_on() is None


async def test_follow_desired_on_missing_source_returns_none(hass):
    engine = _make_engine(hass)
    assert engine._follow_desired_on() is None


async def test_follow_desired_on_no_source_configured(hass):
    engine = _make_engine(hass, _make_config(source_entity=None))
    assert engine._follow_desired_on() is None


async def test_public_follow_desired_on(hass):
    engine = _make_engine(hass)
    hass.states.async_set("binary_sensor.motion", "on")
    assert engine.follow_desired_on() is True


async def test_public_follow_desired_on_none_for_non_dynamic_state(hass):
    engine = _make_engine(hass, _make_config(mode=MODE_FIXED_STATE))
    assert engine.follow_desired_on() is None


# ---------------------------------------------------------------------------
# mirror / invert enforcement
# ---------------------------------------------------------------------------


async def test_mirror_source_on_turns_target_on(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert calls, "expected a turn_on service call"
    assert calls[0].service == "turn_on"
    assert calls[0].data["entity_id"] == "light.hallway"


async def test_mirror_source_off_turns_target_off(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "on")
    hass.states.async_set("binary_sensor.motion", "off")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert calls
    assert calls[0].service == "turn_off"


async def test_invert_source_on_turns_target_off(hass: HomeAssistant):
    engine = _make_engine(hass, _make_config(follow_invert=True))
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "on")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert calls
    assert calls[0].service == "turn_off"


# ---------------------------------------------------------------------------
# idempotence / offline / source==target
# ---------------------------------------------------------------------------


async def test_idempotent_no_call_when_target_already_matches(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "on")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert not calls


async def test_source_offline_no_enforcement(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "unavailable")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert not calls


async def test_dynamic_state_source_is_target_skip_reason(hass: HomeAssistant):
    config = _make_config(
        target_entities=["binary_sensor.motion"],
        source_entity="binary_sensor.motion",
    )
    engine = _make_engine(hass, config)
    triggered, reason = engine._dynamic_state_trigger_decision(
        "binary_sensor.motion", _state_obj("on")
    )
    assert triggered is False
    assert reason == "source_is_target"


async def test_dynamic_state_target_offline_no_compare(hass: HomeAssistant):
    engine = _make_engine(hass)
    hass.states.async_set("binary_sensor.motion", "on")
    triggered, reason = engine._dynamic_state_trigger_decision(
        "light.hallway", _state_obj("unavailable")
    )
    assert triggered is False
    assert reason is None
    triggered, reason = engine._dynamic_state_trigger_decision("light.hallway", None)
    assert triggered is False


# ---------------------------------------------------------------------------
# source-driven sweep + broadcast
# ---------------------------------------------------------------------------


async def test_source_change_broadcasts_when_status_unchanged(hass: HomeAssistant):
    """A source change moves follow_desired_on (exposed on the status sensor for
    the card). If overall status stays the same bucket, _set_status dedupes — the
    engine must force a broadcast so the stale desired value doesn't stick."""
    engine = _make_engine(hass)
    engine._startup_complete = True
    _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "on")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )

    broadcasts: list[None] = []
    unsub = async_dispatcher_connect(
        hass,
        signal_for_rule(engine.config.unique_id),
        callback(lambda *_a: broadcasts.append(None)),
    )
    try:
        hass.states.async_set("binary_sensor.motion", "off")
        await engine.async_evaluate(
            "binary_sensor.motion", hass.states.get("binary_sensor.motion")
        )
        await hass.async_block_till_done()
    finally:
        unsub()
    assert broadcasts, "source change must broadcast so follow_desired_on refreshes"


async def test_source_change_while_suppressed_broadcasts(hass: HomeAssistant):
    """A dynamic-mode source change while the rule is SUPPRESSED must still
    broadcast. Status stays SUPPRESSED so _set_status dedupes, but the source
    moved follow_desired_on (card-visible) — the is_source guard forces a refresh.
    dynamic_attribute rides the same guard branch (attribute_desired_value), so a
    separate attribute-mode test would exercise an identical path.
    """
    engine = _make_engine(hass)
    engine._startup_complete = True
    _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "on")
    hass.states.async_set("binary_sensor.motion", "on")
    # Prime SUPPRESSED directly (no async_suppress — avoids a lingering timer).
    engine._state.suppressed_until = dt_util.now() + timedelta(minutes=10)
    engine._set_status(STATUS_SUPPRESSED)
    assert engine.current_status() == STATUS_SUPPRESSED

    broadcasts: list[None] = []
    unsub = async_dispatcher_connect(
        hass,
        signal_for_rule(engine.config.unique_id),
        callback(lambda *_a: broadcasts.append(None)),
    )
    try:
        hass.states.async_set("binary_sensor.motion", "off")
        await engine.async_evaluate(
            "binary_sensor.motion", hass.states.get("binary_sensor.motion")
        )
        await hass.async_block_till_done()
    finally:
        unsub()
    assert engine.current_status() == STATUS_SUPPRESSED
    assert broadcasts, "source change must broadcast even when rule is suppressed"


async def test_source_change_while_conditional_broadcasts(hass: HomeAssistant):
    """A dynamic-mode source change while the rule is CONDITIONAL (flags unmet)
    must still broadcast. Status stays CONDITIONAL so _set_status dedupes, but the
    source moved follow_desired_on — the is_source guard forces a refresh.
    """
    config = _make_config(flags=[Flag(entity="input_boolean.guard", match_state="on")])
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    _collect_turn_on_off(hass)
    hass.states.async_set("input_boolean.guard", "off")  # flag unmet → CONDITIONAL
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")

    # Prime status to CONDITIONAL via a source event.
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    assert engine.current_status() == STATUS_CONDITIONAL

    broadcasts: list[None] = []
    unsub = async_dispatcher_connect(
        hass,
        signal_for_rule(engine.config.unique_id),
        callback(lambda *_a: broadcasts.append(None)),
    )
    try:
        hass.states.async_set("binary_sensor.motion", "off")
        await engine.async_evaluate(
            "binary_sensor.motion", hass.states.get("binary_sensor.motion")
        )
        await hass.async_block_till_done()
    finally:
        unsub()
    assert engine.current_status() == STATUS_CONDITIONAL
    assert broadcasts, "source change must broadcast even when status stays CONDITIONAL"


# ---------------------------------------------------------------------------
# flags gating
# ---------------------------------------------------------------------------


async def test_dynamic_state_flags_gate_conditional_no_enforce(hass: HomeAssistant):
    config = _make_config(flags=[Flag(entity="input_boolean.guard", match_state="on")])
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("input_boolean.guard", "off")  # flag unmet
    hass.states.async_set("binary_sensor.motion", "on")
    hass.states.async_set("light.hallway", "off")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert engine.current_status() == STATUS_CONDITIONAL
    assert not calls


async def test_dynamic_state_flags_met_enforces(hass: HomeAssistant):
    config = _make_config(flags=[Flag(entity="input_boolean.guard", match_state="on")])
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("input_boolean.guard", "on")
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert calls and calls[0].service == "turn_on"


# ---------------------------------------------------------------------------
# delay / debounce
# ---------------------------------------------------------------------------


async def test_dynamic_state_delay_schedules_pending(hass: HomeAssistant):
    config = _make_config(delay_seconds=30)
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    with patch(
        "custom_components.entity_guard.rule_engine.async_call_later"
    ) as mock_later:
        mock_later.return_value = MagicMock()
        await engine.async_evaluate(
            "binary_sensor.motion", hass.states.get("binary_sensor.motion")
        )
        await hass.async_block_till_done()
    assert engine.current_status() == STATUS_PENDING
    assert "light.hallway" in engine._pending_enforcements
    assert "binary_sensor.motion" not in engine._pending_enforcements


async def test_dynamic_state_delayed_fire_recomputes_source_flipped_back(
    hass: HomeAssistant,
):
    """A delayed enforce re-derives desired from the CURRENT source at fire time.
    Source flipped back during the delay -> target already matches -> no enforce."""
    config = _make_config(delay_seconds=30)
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")

    captured = {}

    def _fake_later(_hass, _delay, cb):
        captured["cb"] = cb
        return MagicMock()

    with patch(
        "custom_components.entity_guard.rule_engine.async_call_later", _fake_later
    ):
        await engine.async_evaluate(
            "binary_sensor.motion", hass.states.get("binary_sensor.motion")
        )
        await hass.async_block_till_done()
    assert engine.current_status() == STATUS_PENDING
    assert "cb" in captured

    hass.states.async_set("binary_sensor.motion", "off")
    cb = captured["cb"]
    getattr(cb, "target", cb)(dt_util.now())
    await hass.async_block_till_done()
    assert not calls


async def test_dynamic_state_offline_cancels_pending(hass: HomeAssistant):
    config = _make_config(delay_seconds=30)
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    with patch(
        "custom_components.entity_guard.rule_engine.async_call_later"
    ) as mock_later:
        mock_later.return_value = MagicMock()
        await engine.async_evaluate(
            "binary_sensor.motion", hass.states.get("binary_sensor.motion")
        )
        await hass.async_block_till_done()
    assert "light.hallway" in engine._pending_enforcements

    hass.states.async_set("binary_sensor.motion", "unavailable")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert "light.hallway" not in engine._pending_enforcements


async def test_dynamic_state_debounce_sets_cooldown(hass: HomeAssistant):
    config = _make_config(debounce_enabled=True, debounce_seconds=60)
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert "light.hallway" in engine.state.cooldowns
    await engine.async_unload()


# ---------------------------------------------------------------------------
# _resolve_service + _event_target (dynamic_state)
# ---------------------------------------------------------------------------


async def test_resolve_service_dynamic_state_requires_override(hass: HomeAssistant):
    engine = _make_engine(hass)
    with pytest.raises(AssertionError):
        engine._resolve_service("light.hallway")


async def test_resolve_service_dynamic_state_on_off(hass: HomeAssistant):
    engine = _make_engine(hass)
    on = engine._resolve_service("light.hallway", state_override="on")
    off = engine._resolve_service("light.hallway", state_override="off")
    assert on == ("light", "turn_on", {"entity_id": "light.hallway"})
    assert off == ("light", "turn_off", {"entity_id": "light.hallway"})


async def test_enforce_source_offline_skips(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = True
    skipped = []
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e)))
    hass.states.async_set("binary_sensor.motion", "unavailable")
    hass.states.async_set("light.hallway", "off")
    await engine._enforce("light.hallway")
    await hass.async_block_till_done()
    assert any(e.data["reason"] == "source_offline" for e in skipped)


async def test_event_target_dynamic_state_string(hass: HomeAssistant):
    engine = _make_engine(hass)
    hass.states.async_set("binary_sensor.motion", "on")
    assert engine._event_target() == "follow:binary_sensor.motion:on"


async def test_event_target_uses_driven_direction_not_reread(hass: HomeAssistant):
    engine = _make_engine(hass)
    hass.states.async_set("binary_sensor.motion", "off")
    assert (
        engine._event_target(follow_direction="on") == "follow:binary_sensor.motion:on"
    )
    hass.states.async_set("binary_sensor.motion", "on")
    assert (
        engine._event_target(follow_direction="off")
        == "follow:binary_sensor.motion:off"
    )


async def test_enforced_event_target_matches_driven_direction(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = True
    events = []
    hass.bus.async_listen(EVENT_ENFORCED, callback(lambda e: events.append(e)))
    _collect_turn_on_off(hass)
    hass.states.async_set("binary_sensor.motion", "on")
    hass.states.async_set("light.hallway", "off")
    await engine._enforce("light.hallway")
    await hass.async_block_till_done()
    assert events
    assert events[0].data["target"] == "follow:binary_sensor.motion:on"
    assert events[0].data["trigger"] == "dynamic_state"


async def test_setup_watches_source(hass: HomeAssistant):
    engine = _make_engine(hass)
    hass.states.async_set("binary_sensor.motion", "off")
    hass.states.async_set("light.hallway", "off")
    await engine.async_setup()
    calls = _collect_turn_on_off(hass)
    # Before startup grace completes, a source change is ignored (no enforce).
    hass.states.async_set("binary_sensor.motion", "on")
    await hass.async_block_till_done()
    assert not calls
    await engine.async_unload()


async def test_startup_grace_ignores_source(hass: HomeAssistant):
    engine = _make_engine(hass)
    engine._startup_complete = False
    calls = _collect_turn_on_off(hass)
    hass.states.async_set("binary_sensor.motion", "on")
    hass.states.async_set("light.hallway", "off")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert not calls


# ===========================================================================
# dynamic_attribute
# ===========================================================================


async def test_dynamic_attr_value_from_state_drives_target(hass: HomeAssistant):
    """source.state is the live value; target brightness is set to it."""
    engine = _make_engine(hass, _make_attr_config())
    engine._startup_complete = True
    calls = _collect_light_turn_on(hass)
    hass.states.async_set("binary_sensor.motion", "150")
    hass.states.async_set("light.hallway", "on", {"brightness": 10})
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert calls
    assert calls[0].data["entity_id"] == "light.hallway"
    # G-202: brightness is an int kwarg → coerced once from the '150' state.
    assert calls[0].data["brightness"] == 150


async def test_dynamic_attr_value_from_attribute_drives_target(hass: HomeAssistant):
    """source.attributes[source_attribute] is the live value."""
    config = _make_attr_config(
        source_entity="light.source",
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        source_attribute="brightness",
    )
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    calls = _collect_light_turn_on(hass)
    hass.states.async_set("light.source", "on", {"brightness": 200})
    hass.states.async_set("light.hallway", "on", {"brightness": 10})
    await engine.async_evaluate("light.source", hass.states.get("light.source"))
    await hass.async_block_till_done()
    assert calls
    assert calls[0].data["brightness"] == 200


async def test_dynamic_attr_idempotent_when_target_matches(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    engine._startup_complete = True
    calls = _collect_light_turn_on(hass)
    hass.states.async_set("binary_sensor.motion", "150")
    hass.states.async_set("light.hallway", "on", {"brightness": 150})
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert not calls  # already 150 -> no re-enforce


async def test_dynamic_attr_target_off_no_action(hass: HomeAssistant):
    """Like fixed_attribute: target offline/unknown -> not-triggered."""
    engine = _make_engine(hass, _make_attr_config())
    hass.states.async_set("binary_sensor.motion", "150")
    triggered, reason = engine._dynamic_attribute_trigger_decision(
        "light.hallway", _state_obj("unavailable")
    )
    assert triggered is False
    assert reason is None
    triggered, _ = engine._dynamic_attribute_trigger_decision("light.hallway", None)
    assert triggered is False


async def test_dynamic_attr_source_offline_not_triggered(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    hass.states.async_set("binary_sensor.motion", "unavailable")
    triggered, reason = engine._dynamic_attribute_trigger_decision(
        "light.hallway", _state_obj("on", {"brightness": 10})
    )
    assert triggered is False
    assert reason is None


async def test_dynamic_attr_source_missing_attr_not_triggered(hass: HomeAssistant):
    config = _make_attr_config(
        source_entity="light.source",
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        source_attribute="brightness",
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("light.source", "on", {})  # no brightness attr
    triggered, reason = engine._dynamic_attribute_trigger_decision(
        "light.hallway", _state_obj("on", {"brightness": 10})
    )
    assert triggered is False
    assert reason is None


async def test_dynamic_attr_enforce_source_unavailable_skips(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    engine._startup_complete = True
    skipped = []
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e)))
    hass.states.async_set("binary_sensor.motion", "unavailable")
    hass.states.async_set("light.hallway", "on", {"brightness": 10})
    await engine._enforce("light.hallway")
    await hass.async_block_till_done()
    assert any(e.data["reason"] == "source_value_unavailable" for e in skipped)


async def test_dynamic_attr_source_is_target_skip(hass: HomeAssistant):
    config = _make_attr_config(
        target_entities=["binary_sensor.motion"],
        source_entity="binary_sensor.motion",
    )
    engine = _make_engine(hass, config)
    triggered, reason = engine._dynamic_attribute_trigger_decision(
        "binary_sensor.motion", _state_obj("on", {"brightness": 5})
    )
    assert triggered is False
    assert reason == "source_is_target"


async def test_dynamic_attr_no_attribute_configured_not_triggered(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config(attribute=None))
    hass.states.async_set("binary_sensor.motion", "150")
    triggered, _ = engine._dynamic_attribute_trigger_decision(
        "light.hallway", _state_obj("on", {"brightness": 10})
    )
    assert triggered is False


async def test_resolve_service_dynamic_attr_requires_value_override(
    hass: HomeAssistant,
):
    engine = _make_engine(hass, _make_attr_config())
    with pytest.raises(AssertionError):
        engine._resolve_service("light.hallway")


async def test_resolve_service_dynamic_attr_folds_value(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    svc = engine._resolve_service("light.hallway", value_override=123)
    assert svc is not None
    domain, service, data = svc
    assert (domain, service) == ("light", "turn_on")
    assert data["entity_id"] == "light.hallway"
    assert data["brightness"] == 123


# ---------------------------------------------------------------------------
# _attr_values_match
# ---------------------------------------------------------------------------


async def test_attr_values_match_numeric_string_vs_int(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    assert engine._attr_values_match("brightness", "50", 50) is True
    assert engine._attr_values_match("brightness", "50", 60) is False


async def test_attr_values_match_string_fallback(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config(attribute="preset"))
    assert engine._attr_values_match("preset", "eco", "eco") is True
    assert engine._attr_values_match("preset", "eco", "boost") is False


async def test_attr_values_match_rgb_tolerance(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config(attribute=ATTR_RGB_COLOR))
    assert engine._attr_values_match(ATTR_RGB_COLOR, [255, 0, 0], [255, 2, 2]) is True
    assert engine._attr_values_match(ATTR_RGB_COLOR, [255, 0, 0], [0, 0, 255]) is False
    # Unparseable -> no match.
    assert engine._attr_values_match(ATTR_RGB_COLOR, "bad", [1, 2, 3]) is False


async def test_attr_values_match_kelvin_tolerance(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config(attribute=ATTR_COLOR_TEMP_KELVIN))
    assert engine._attr_values_match(ATTR_COLOR_TEMP_KELVIN, 3000, 3010) is True
    assert engine._attr_values_match(ATTR_COLOR_TEMP_KELVIN, 3000, 5000) is False
    assert engine._attr_values_match(ATTR_COLOR_TEMP_KELVIN, "bad", 3000) is False


# ---------------------------------------------------------------------------
# _dynamic_source_value
# ---------------------------------------------------------------------------


async def test_dynamic_source_value_state(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    hass.states.async_set("binary_sensor.motion", "150")
    assert engine._dynamic_source_value() == 150  # G-202: int kwarg coerced


async def test_dynamic_source_value_attribute(hass: HomeAssistant):
    config = _make_attr_config(
        source_entity="light.source",
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        source_attribute="brightness",
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("light.source", "on", {"brightness": 77})
    assert engine._dynamic_source_value() == 77


async def test_dynamic_source_value_guards(hass: HomeAssistant):
    # No source configured.
    engine = _make_engine(hass, _make_attr_config(source_entity=None))
    assert engine._dynamic_source_value() is None
    # Source absent.
    engine2 = _make_engine(hass, _make_attr_config())
    assert engine2._dynamic_source_value() is None
    # Source offline.
    hass.states.async_set("binary_sensor.motion", "unavailable")
    assert engine2._dynamic_source_value() is None
    # from=attribute but no source_attribute name.
    config = _make_attr_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute=None
    )
    engine3 = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": 5})
    assert engine3._dynamic_source_value() is None


# ---------------------------------------------------------------------------
# _event_target (dynamic_attribute)
# ---------------------------------------------------------------------------


async def test_event_target_dynamic_attr_from_state(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    hass.states.async_set("binary_sensor.motion", "150")
    assert engine._event_target() == "follow:binary_sensor.motion->brightness=150"


async def test_event_target_dynamic_attr_from_attribute(hass: HomeAssistant):
    config = _make_attr_config(
        source_entity="light.source",
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        source_attribute="brightness",
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("light.source", "on", {"brightness": 88})
    assert engine._event_target() == "follow:light.source.brightness->brightness=88"


async def test_event_target_dynamic_attr_uses_driven_value(hass: HomeAssistant):
    engine = _make_engine(hass, _make_attr_config())
    hass.states.async_set("binary_sensor.motion", "999")
    # follow_value wins over a live re-read.
    assert (
        engine._event_target(follow_value=42)
        == "follow:binary_sensor.motion->brightness=42"
    )


# ---------------------------------------------------------------------------
# dynamic_state reading a SOURCE ATTRIBUTE (common source picker) + _value_is_on
# ---------------------------------------------------------------------------


async def test_dynamic_state_from_attribute_truthy_on(hass: HomeAssistant):
    """dynamic_state reading a source attribute: a truthy value → desired ON."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute="brightness"
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": 150})
    assert engine._follow_desired_on() is True


@pytest.mark.parametrize(("value", "want"), [(10**400, True), (-(10**400), True)])
async def test_dynamic_state_from_attribute_huge_int_is_on(
    hass: HomeAssistant, value, want
):
    """HA stores any attribute value: a huge int is a finite non-zero → ON, never an
    OverflowError out of the source read (math.isfinite(10**400) raises)."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute="brightness"
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": value})
    assert engine._follow_desired_on() is want


async def test_dynamic_state_from_attribute_zero_off(hass: HomeAssistant):
    """A zero attribute value → desired OFF."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute="brightness"
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": 0})
    assert engine._follow_desired_on() is False


async def test_dynamic_state_from_attribute_invert(hass: HomeAssistant):
    """invert flips the attribute-derived on/off."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        source_attribute="brightness",
        follow_invert=True,
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": 150})
    assert engine._follow_desired_on() is False


async def test_dynamic_state_from_attribute_missing_none(hass: HomeAssistant):
    """Missing source attribute → None (not-triggered)."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute="brightness"
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {})
    assert engine._follow_desired_on() is None


async def test_dynamic_state_from_attribute_no_name_none(hass: HomeAssistant):
    """source_value_from=attribute but no source_attribute set → None."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute=None
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": 150})
    assert engine._follow_desired_on() is None


async def test_dynamic_state_from_attribute_offline_none(hass: HomeAssistant):
    """Source offline → None even with an attribute picker."""
    config = _make_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute="brightness"
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "unavailable", {"brightness": 150})
    assert engine._follow_desired_on() is None


@pytest.mark.parametrize(
    "value,expected",
    [
        (True, True),
        (False, False),
        (150, True),
        (0, False),
        (0.0, False),
        (12.5, True),
        ("on", True),
        ("home", True),
        ("off", False),
        ("false", False),
        ("0", False),
        ("none", False),
        ("", False),
        ("150", True),
        ("idle", False),  # non-on-ish word → off (matches state path)
        ("nan", False),  # non-finite numeric string → not on-ish → off
        ("inf", False),
        (float("nan"), False),  # non-finite float → off
        (float("inf"), False),
        ([1, 2, 3], True),
        (None, False),
    ],
)
def test_value_is_on(value, expected):
    assert _value_is_on(value) is expected


# ---------------------------------------------------------------------------
# attribute_desired_value accessor (card bound-row desired value)
# ---------------------------------------------------------------------------


async def test_attribute_desired_value_dynamic_attribute(hass: HomeAssistant):
    """dynamic_attribute → live source value (via _dynamic_source_value)."""
    config = _make_attr_config(
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE, source_attribute="brightness"
    )
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on", {"brightness": 180})
    assert engine.attribute_desired_value() == 180
    # Source attribute missing → None (card shows holding).
    hass.states.async_set("binary_sensor.motion", "on", {})
    assert engine.attribute_desired_value() is None


async def test_attribute_desired_value_fixed_attribute(hass: HomeAssistant):
    """fixed_attribute → the configured target_value."""
    config = _make_config(mode=MODE_FIXED_ATTRIBUTE, attribute="brightness")
    config.target_value = 120
    engine = _make_engine(hass, config)
    assert engine.attribute_desired_value() == 120


async def test_attribute_desired_value_none_for_state_modes(hass: HomeAssistant):
    """State modes have no attribute desired value → None."""
    engine = _make_engine(hass, _make_config(mode=MODE_DYNAMIC_STATE))
    assert engine.attribute_desired_value() is None
    engine2 = _make_engine(hass, _make_config(mode=MODE_FIXED_STATE))
    assert engine2.attribute_desired_value() is None


async def test_dynamic_attribute_color_skips_when_light_off(hass: HomeAssistant):
    """Enforce-time color guard must cover dynamic_attribute, not just fixed.

    A dynamic_attribute rule driving rgb_color onto an OFF light must SKIP with
    "light_off" rather than light.turn_on (which would turn the light on). The
    enforce-time guard previously gated on MODE_FIXED_ATTRIBUTE only, so a
    dynamic rule slipped through and wrongly powered the target on.
    """
    config = _make_attr_config(
        attribute=ATTR_RGB_COLOR,
        source_entity="light.source",
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        source_attribute="rgb_color",
    )
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    skipped = []
    service = AsyncMock()
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e)))
    hass.services.async_register("light", "turn_on", service)
    # Source supplies the desired color; target light is OFF.
    hass.states.async_set("light.source", "on", {"rgb_color": [255, 0, 0]})
    hass.states.async_set("light.bedroom", "off", {"rgb_color": [0, 0, 255]})

    await engine.async_evaluate("light.bedroom", hass.states.get("light.bedroom"))
    await hass.async_block_till_done()

    service.assert_not_awaited()
    assert any(e.data["reason"] == "light_off" for e in skipped)


# ===========================================================================
# Feature A: per-target outcomes (RuleRuntimeState.target_outcomes)
# ===========================================================================


async def test_target_outcomes_ok_on_successful_enforce(hass: HomeAssistant):
    """A successful enforce records outcome='ok' keyed by the TARGET entity."""
    engine = _make_engine(hass)
    engine._startup_complete = True
    _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    o = engine.state.target_outcomes["light.hallway"]
    assert o["outcome"] == "ok"
    assert o["reason"] is None
    assert o["error"] is None
    assert o["at"] is not None


async def test_target_outcomes_skipped_records_reason(hass: HomeAssistant):
    """A skip (source offline) records outcome='skipped' + the reason string."""
    engine = _make_engine(hass)
    engine._startup_complete = True
    # Force the enforce path far enough to hit a skip: desired known, but make the
    # source value resolve to None at enforce time → "source_offline" skip.
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    # Drive one successful enforce first so there IS a target key, then flip the
    # source offline and re-enforce the SAME target directly.
    await engine._enforce("light.hallway", trigger_context_id=None)
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.motion", "unavailable")
    await engine._enforce("light.hallway", trigger_context_id=None)
    await hass.async_block_till_done()
    o = engine.state.target_outcomes["light.hallway"]
    assert o["outcome"] == "skipped"
    assert o["reason"] == "source_offline"


async def test_target_outcomes_failed_on_service_error(hass: HomeAssistant):
    """A raising service call records outcome='failed' + the error string."""
    engine = _make_engine(hass)
    engine._startup_complete = True

    async def _boom(call):
        raise RuntimeError("device offline")

    for domain in ("homeassistant", "light"):
        hass.services.async_register(domain, "turn_on", _boom)
        hass.services.async_register(domain, "turn_off", _boom)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    o = engine.state.target_outcomes["light.hallway"]
    assert o["outcome"] == "failed"
    assert o["reason"] == "service_call_failed"
    assert "device offline" in o["error"]


async def test_target_outcomes_recovery_overwrites_to_ok(hass: HomeAssistant):
    """A target that failed then enforces cleanly has its entry overwritten to ok."""
    engine = _make_engine(hass)
    engine._startup_complete = True
    # Seed a failed outcome directly, then a clean enforce must overwrite it.
    engine.state.target_outcomes["light.hallway"] = {
        "outcome": "failed",
        "reason": "service_call_failed",
        "error": "boom",
        "at": dt_util.now(),
    }
    _collect_turn_on_off(hass)
    hass.states.async_set("light.hallway", "off")
    hass.states.async_set("binary_sensor.motion", "on")
    await engine.async_evaluate(
        "binary_sensor.motion", hass.states.get("binary_sensor.motion")
    )
    await hass.async_block_till_done()
    assert engine.state.target_outcomes["light.hallway"]["outcome"] == "ok"
    assert engine.state.target_outcomes["light.hallway"]["error"] is None


# ---------------------------------------------------------------------------
# multi-state target reached-check (climate/water_heater follow target)
# ---------------------------------------------------------------------------


async def test_climate_target_at_running_mode_reads_reached(hass: HomeAssistant):
    """A climate target driven on settles to 'heat' (never literal 'on'). The
    reached-check must read 'heat' as on so desired-ON does NOT retrigger — else
    the verify self-heal loops to a spurious unreachable_loop suppression."""
    config = _make_config(target_entities=["climate.living_room"])
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on")  # desired_on = True
    # Target correctly running at 'heat' → should read reached → NOT triggered.
    triggered, reason = engine._dynamic_state_trigger_decision(
        "climate.living_room", _state_obj("heat")
    )
    assert triggered is False, "climate at 'heat' with desired-ON must read reached"
    assert reason is None


async def test_climate_target_off_while_desired_on_triggers(hass: HomeAssistant):
    """Control: a climate target at 'off' with desired-ON is genuinely not reached."""
    config = _make_config(target_entities=["climate.living_room"])
    engine = _make_engine(hass, config)
    hass.states.async_set("binary_sensor.motion", "on")  # desired_on = True
    triggered, _ = engine._dynamic_state_trigger_decision(
        "climate.living_room", _state_obj("off")
    )
    assert triggered is True, "climate 'off' with desired-ON must still trigger"


# ---------------------------------------------------------------------------
# self-heal streak reset on disable / master-off (fresh budget on re-enable)
# ---------------------------------------------------------------------------


async def test_disable_resets_consecutive_exhaustions(hass: HomeAssistant):
    """Disabling a rule mid-self-heal must clear the dead-device streak so a
    re-enable starts a fresh budget (not trip the kill-switch early)."""
    engine = _make_engine(hass)
    engine._startup_complete = True
    engine._consecutive_exhaustions["light.hallway"] = 4
    engine._verify_attempts["light.hallway"] = 2
    engine.set_enabled(False)
    assert "light.hallway" not in engine._consecutive_exhaustions
    assert "light.hallway" not in engine._verify_attempts


async def test_master_off_resets_consecutive_exhaustions(hass: HomeAssistant):
    """Master switch going OFF must clear the self-heal markers (NEW-1): a master off→on
    cycle starts a fresh budget, mirroring the per-rule disable path."""
    master = {"on": True}
    config = _make_config()
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.set_rule_state.return_value = None
    store.runtime_to_blob = EntityGuardStore.runtime_to_blob
    store.blob_to_runtime = EntityGuardStore.blob_to_runtime
    engine = RuleEngine(hass, config, store, lambda: master["on"])
    engine._startup_complete = True
    engine._consecutive_exhaustions["light.hallway"] = 4
    engine._verify_attempts["light.hallway"] = 2
    master["on"] = False
    engine._handle_master_changed()
    assert "light.hallway" not in engine._consecutive_exhaustions
    # _verify_attempts must be cleared too — guards the master-off line that
    # would otherwise be unasserted (coverage-asymmetry gap).
    assert "light.hallway" not in engine._verify_attempts


async def test_master_off_cancels_armed_verify(hass: HomeAssistant):
    """Master-OFF must also cancel an armed verify timer (symmetry with the disable
    path): otherwise an orphaned deadline survives master-off and fires a spurious
    CANCELLED / no-op after master-ON. Asserts _pending_verifications is cleared."""
    master = {"on": True}
    config = _make_config()
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.set_rule_state.return_value = None
    store.runtime_to_blob = EntityGuardStore.runtime_to_blob
    store.blob_to_runtime = EntityGuardStore.blob_to_runtime
    engine = RuleEngine(hass, config, store, lambda: master["on"])
    engine._startup_complete = True
    # Simulate an armed verify timer for the target.
    engine._pending_verifications["light.hallway"] = MagicMock()
    master["on"] = False
    engine._handle_master_changed()
    assert "light.hallway" not in engine._pending_verifications
    """Guard the master-OFF edge gate: master coming ON (or a re-derive while master
    is already on) must NOT wipe a legitimately-climbing streak. Removing the
    `if not self._master_enabled_getter()` guard would silently fail this."""
    master = {"on": True}
    config = _make_config()
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.set_rule_state.return_value = None
    store.runtime_to_blob = EntityGuardStore.runtime_to_blob
    store.blob_to_runtime = EntityGuardStore.blob_to_runtime
    engine = RuleEngine(hass, config, store, lambda: master["on"])
    engine._startup_complete = True
    engine._consecutive_exhaustions["light.hallway"] = 4
    # Master is ON — _handle_master_changed must leave the streak alone.
    engine._handle_master_changed()
    assert engine._consecutive_exhaustions.get("light.hallway") == 4


async def test_source_read_uses_per_domain_on_states(hass: HomeAssistant):
    """G-203 (deliberate rewrite of test_source_read_unaffected_by_multistate_fix):
    the SOURCE read now uses the same per-domain rule as the target. A climate
    source in 'heat' is ON (DOMAIN_ON_STATES), 'off' is OFF; a numeric-string
    source parses as a number ('1.0' on, '0' off) via _value_is_on semantics."""
    config = _make_config(source_entity="climate.thermostat")
    engine = _make_engine(hass, config)
    hass.states.async_set("climate.thermostat", "heat")
    assert engine._follow_desired_on() is True
    hass.states.async_set("climate.thermostat", "off")
    assert engine._follow_desired_on() is False

    engine = _make_engine(hass, _make_config(source_entity="input_number.level"))
    hass.states.async_set("input_number.level", "1.0")
    assert engine._follow_desired_on() is True
    hass.states.async_set("input_number.level", "0")
    assert engine._follow_desired_on() is False


async def test_climate_verify_confirms_not_loops(hass: HomeAssistant):
    """End-to-end headline guard for Finding 1: a verify-enabled dynamic_state rule
    whose climate target is correctly running at 'heat' (desired-ON) must CONFIRM
    reached via the target reached-check — NOT read not-reached and spiral the
    self-heal into a spurious unreachable_loop. Pre-fix the comparator read 'heat'
    ∉ FOLLOW_ON_STATES → not reached → exhaustion climbs. Post-fix: reached, streak 0."""
    config = _make_config(
        target_entities=["climate.living_room"],
        verify_enabled=True,
    )
    engine = _make_engine(hass, config)
    engine._startup_complete = True
    hass.states.async_set("binary_sensor.motion", "on")  # desired_on = True
    hass.states.async_set("climate.living_room", "heat")  # correctly running

    trips = []
    orig = engine._trigger_loop_protection

    async def _spy(entity_id, *, cause="rate_limit"):
        trips.append(cause)
        await orig(entity_id, cause=cause)

    engine._trigger_loop_protection = _spy

    # The target reached-check is the gate the loop hinges on: 'heat' must read
    # reached so no corrective/exhaustion path is ever entered.
    triggered, _ = engine._dynamic_state_trigger_decision(
        "climate.living_room", hass.states.get("climate.living_room")
    )
    assert triggered is False, "climate 'heat' desired-ON must read reached"
    assert engine._consecutive_exhaustions.get("climate.living_room", 0) == 0
    assert trips == [], "must never trip loop protection on a correctly-running target"


async def _brightness_follow_off_light(hass, **overrides):
    """dynamic_attribute brightness rule, source 150, target light OFF."""
    engine = _make_engine(
        hass, _make_attr_config(source_entity="input_number.lvl", **overrides)
    )
    engine._startup_complete = True
    skipped, service = [], AsyncMock()
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e)))
    hass.services.async_register("light", "turn_on", service)
    hass.states.async_set("input_number.lvl", "150")
    hass.states.async_set("light.hallway", "off")
    return engine, skipped, service


async def test_dynamic_numeric_attribute_waits_while_light_off(hass: HomeAssistant):
    """(b) A numeric dynamic_attribute rule must not power an OFF light on:
    skip light_off like colour rules, then act once the light is on."""
    engine, skipped, service = await _brightness_follow_off_light(hass)

    await engine.async_evaluate("light.hallway", hass.states.get("light.hallway"))
    await hass.async_block_till_done()
    service.assert_not_awaited()
    assert [e.data["reason"] for e in skipped] == ["light_off"]
    assert engine.target_compliance() == {"light.hallway": None}

    hass.states.async_set("light.hallway", "on", {"brightness": 40})
    await engine.async_evaluate("light.hallway", hass.states.get("light.hallway"))
    await hass.async_block_till_done()
    service.assert_awaited_once()
    assert service.await_args.args[0].data["brightness"] == 150


async def test_dynamic_numeric_forced_enforce_sends_even_while_light_off(
    hass: HomeAssistant,
):
    """A forced press always sends (maintainer decision), even to an OFF light;
    only the automatic path waits."""
    engine, skipped, service = await _brightness_follow_off_light(hass)

    await engine.async_test_enforce()
    await hass.async_block_till_done()
    service.assert_awaited_once()
    assert skipped == []


async def test_dynamic_numeric_off_light_schedules_no_delayed_enforce(
    hass: HomeAssistant,
):
    """Decision-time skip: an OFF light never arms the delay timer (no ENFORCING
    paint, no pending turn_on parked for later)."""
    engine, skipped, service = await _brightness_follow_off_light(
        hass, delay_seconds=30
    )

    await engine.async_evaluate("light.hallway", hass.states.get("light.hallway"))
    await hass.async_block_till_done()
    assert engine.pending_enforcement_due() == {}
    assert [e.data["reason"] for e in skipped] == ["light_off"]
    service.assert_not_awaited()


@pytest.mark.parametrize(
    "word", ["heating", "cooling", "drying", "fan", "preheating", "defrosting"]
)
def test_value_is_on_attribute_running_words(word):
    """S9: running words are ON only with the attribute on-word set; the default
    (state path) set keeps them OFF."""
    from custom_components.entity_guard.const import FOLLOW_ATTRIBUTE_ON_STATES

    assert _value_is_on(word, FOLLOW_ATTRIBUTE_ON_STATES) is True
    assert _value_is_on(word.upper(), FOLLOW_ATTRIBUTE_ON_STATES) is True
    assert _value_is_on(word) is False
    assert _value_is_on("idle", FOLLOW_ATTRIBUTE_ON_STATES) is False
    assert _value_is_on("off", FOLLOW_ATTRIBUTE_ON_STATES) is False
