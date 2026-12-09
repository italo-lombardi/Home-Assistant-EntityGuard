"""Follow-mode SOURCE reads (G-203) and dynamic_attribute numeric coercion (G-202).

G-203: the follow (dynamic_state) SOURCE on-ness uses the same per-domain rule as
the target (DOMAIN_ON_STATES: climate heat/cool/…, water_heater eco/gas/… = on);
every other domain reads via _value_is_on, so numeric-string states parse as
numbers ('1.0' on, '0' off).

G-202: a dynamic_attribute rule coerces the source value ONCE (in
_dynamic_source_value) for the int-only service kwargs (brightness, percentage,
color_temp_kelvin), so the comparator and the payload agree and HA's
vol.Coerce(int) schemas accept it. Non-finite / unparsable → None
(source_value_unavailable skip), never a crash that strands ENFORCING.

Every behavioural test drives the real engine: async_setup, the real startup
grace timer, real hass.states.async_set writes and async_mock_service (with the
real LIGHT_TURN_ON_SCHEMA where the payload type matters).
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import homeassistant.helpers.config_validation as cv
import pytest
from homeassistant.components.light import LIGHT_TURN_ON_SCHEMA
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.entity_guard.const import (
    EVENT_SKIPPED,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    SOURCE_VALUE_FROM_ATTRIBUTE,
    SOURCE_VALUE_FROM_STATE,
    STARTUP_GRACE_PERIOD_SECONDS,
    STATUS_ENFORCING,
)
from custom_components.entity_guard.models import RuleConfig
from custom_components.entity_guard.rule_engine import RuleEngine, _normalize_kelvin
from custom_components.entity_guard.storage import EntityGuardStore

LIGHT_SCHEMA = cv.make_entity_service_schema(LIGHT_TURN_ON_SCHEMA)


def _config(**overrides) -> RuleConfig:
    base = {
        "name": "Follow Source",
        "unique_id": "uid-follow-source",
        "target_entities": ["switch.pump"],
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
        "safety_acknowledged": True,
        "source_entity": "climate.living",
        "follow_invert": False,
        "source_value_from": SOURCE_VALUE_FROM_STATE,
        "source_attribute": None,
    }
    base.update(overrides)
    return RuleConfig(**base)


def _engine(hass, config) -> RuleEngine:
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.set_rule_state.return_value = None
    return RuleEngine(hass, config, store, lambda: True)


async def _end_grace(hass) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=STARTUP_GRACE_PERIOD_SECONDS + 1)
    )
    await hass.async_block_till_done()


# --------------------------------------------------------------------------- G-203


@pytest.mark.parametrize(
    ("source", "source_state", "invert", "expect_on"),
    [
        ("climate.living", "heat", False, True),
        ("climate.living", "cool", False, True),
        ("climate.living", "off", False, False),
        ("water_heater.boiler", "eco", False, True),
        ("water_heater.boiler", "gas", False, True),
        ("water_heater.boiler", "off", False, False),
        ("input_number.level", "1.0", False, True),
        ("input_number.level", "0", False, False),
        ("input_number.level", "0.0", False, False),
        ("climate.living", "heat", True, False),  # invert still flips
        ("input_number.level", "0", True, True),
        ("binary_sensor.motion", "on", False, True),  # plain binary unchanged
        ("binary_sensor.motion", "off", False, False),
        ("input_boolean.away", "on", True, False),
    ],
)
async def test_follow_source_reads_per_domain(
    hass: HomeAssistant, source, source_state, invert, expect_on
):
    """The grace-end sweep drives the target in the source's per-domain direction.

    Pre-fix a climate 'heat' / water_heater 'eco' / input_number '1.0' source read
    OFF (flat FOLLOW_ON_STATES) and the target was driven the wrong way.
    """
    on = async_mock_service(hass, "switch", "turn_on")
    off = async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set(source, source_state)
    # Target starts opposite to the expected direction → exactly one command.
    hass.states.async_set("switch.pump", "off" if expect_on else "on")
    engine = _engine(hass, _config(source_entity=source, follow_invert=invert))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert engine.follow_desired_on() is expect_on
        expected, other = (on, off) if expect_on else (off, on)
        assert [c.data["entity_id"] for c in expected] == ["switch.pump"]
        assert other == []
    finally:
        await engine.async_unload()


async def test_climate_source_flip_drives_target(hass: HomeAssistant):
    """Real source listener: thermostat off → heat turns the pump ON; heat → off
    turns it OFF. Pre-fix 'heat' read off, so the heat leg never turned it on."""
    on = async_mock_service(hass, "switch", "turn_on")
    off = async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("climate.living", "off")
    hass.states.async_set("switch.pump", "off")
    engine = _engine(hass, _config())
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert on == [] and off == []  # compliant at grace end

        hass.states.async_set("climate.living", "heat")
        await hass.async_block_till_done()
        assert [c.data["entity_id"] for c in on] == ["switch.pump"]

        hass.states.async_set("switch.pump", "on")  # device ACK
        await hass.async_block_till_done()
        hass.states.async_set("climate.living", "off")
        await hass.async_block_till_done()
        assert [c.data["entity_id"] for c in off] == ["switch.pump"]
        assert len(on) == 1
    finally:
        await engine.async_unload()


# --------------------------------------------------------------------------- G-202


def _attr_config(attribute, target, source="input_number.level", **overrides):
    return _config(
        mode=MODE_DYNAMIC_ATTRIBUTE,
        attribute=attribute,
        target_entities=[target],
        source_entity=source,
        **overrides,
    )


async def _skips(hass):
    out = []

    @callback
    def _rec(event):
        out.append(event.data.get("reason"))

    hass.bus.async_listen(EVENT_SKIPPED, _rec)
    return out


@pytest.mark.parametrize(
    ("source_state", "sent"),
    [("128.0", 128), ("127.6", 128), ("128", 128)],
)
async def test_brightness_from_float_string_passes_real_schema(
    hass: HomeAssistant, source_state, sent
):
    """input_number '128.0' → light.turn_on brightness=128 accepted by the REAL
    LIGHT_TURN_ON_SCHEMA; the device then reports 128 → compliant, no re-enforce.

    Pre-fix the raw string failed vol.Coerce(int) (service_call_failed every
    tick), and a '127.6' source compared 127.6 != 128 → retrigger loop.
    """
    calls = async_mock_service(hass, "light", "turn_on", schema=LIGHT_SCHEMA)
    skips = await _skips(hass)
    hass.states.async_set("input_number.level", source_state)
    hass.states.async_set("light.lamp", "on", {"brightness": 50})
    engine = _engine(hass, _attr_config("brightness", "light.lamp"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert "service_call_failed" not in skips
        assert len(calls) == 1
        assert calls[0].data["brightness"] == sent
        assert type(calls[0].data["brightness"]) is int
        assert engine.attribute_desired_value() == sent

        # Device reports what was sent → comparator agrees → no second command.
        hass.states.async_set("light.lamp", "on", {"brightness": sent})
        await hass.async_block_till_done()
        assert len(calls) == 1
        # A fresh source tick at the same value stays compliant too.
        hass.states.async_set(
            "input_number.level", source_state, {"tick": 1}, force_update=True
        )
        await hass.async_block_till_done()
        assert len(calls) == 1
    finally:
        await engine.async_unload()


async def test_color_temp_kelvin_from_float_string(hass: HomeAssistant):
    """'3000.0' → color_temp_kelvin=3000 passes the real schema and the device's
    3000 reads compliant. Pre-fix the schema rejected it and _normalize_kelvin
    returned None for '3000.0' (always mismatched)."""
    calls = async_mock_service(hass, "light", "turn_on", schema=LIGHT_SCHEMA)
    hass.states.async_set("input_number.level", "3000.0")
    hass.states.async_set("light.lamp", "on", {"color_temp_kelvin": 2700})
    engine = _engine(hass, _attr_config("color_temp_kelvin", "light.lamp"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["color_temp_kelvin"] for c in calls] == [3000]
        hass.states.async_set("light.lamp", "on", {"color_temp_kelvin": 3000})
        await hass.async_block_till_done()
        assert len(calls) == 1
    finally:
        await engine.async_unload()


async def test_percentage_from_float_attribute(hass: HomeAssistant):
    """Source ATTRIBUTE path coerces too: a float 49.6 attribute → percentage=50."""
    calls = async_mock_service(hass, "fan", "set_percentage")
    hass.states.async_set("sensor.speed", "x", {"pct": 49.6})
    hass.states.async_set("fan.ceiling", "on", {"percentage": 10})
    engine = _engine(
        hass,
        _attr_config(
            "percentage",
            "fan.ceiling",
            source="sensor.speed",
            source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
            source_attribute="pct",
        ),
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["percentage"] for c in calls] == [50]
        assert type(calls[0].data["percentage"]) is int
    finally:
        await engine.async_unload()


async def test_float_kwarg_left_to_ha(hass: HomeAssistant):
    """volume_level is not an int kwarg: HA coerces it (cv.small_float), EG passes
    the source value through untouched."""
    calls = async_mock_service(hass, "media_player", "volume_set")
    hass.states.async_set("input_number.level", "0.5")
    hass.states.async_set("media_player.tv", "on", {"volume_level": 0.2})
    engine = _engine(hass, _attr_config("volume_level", "media_player.tv"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["volume_level"] for c in calls] == ["0.5"]
    finally:
        await engine.async_unload()


@pytest.mark.parametrize("bad", ["inf", "-inf", "nan", "bright"])
async def test_unusable_int_source_skips_not_stuck(hass: HomeAssistant, bad):
    """'inf'/'nan'/non-numeric for an int kwarg → no command, a forced run skips
    with source_value_unavailable, and the rule never strands in ENFORCING.

    Pre-fix the raw string went out and failed the real schema
    (service_call_failed) on both the sweep and the forced run.
    """
    calls = async_mock_service(hass, "light", "turn_on", schema=LIGHT_SCHEMA)
    skips = await _skips(hass)
    hass.states.async_set("input_number.level", bad)
    hass.states.async_set("light.lamp", "on", {"brightness": 50})
    engine = _engine(hass, _attr_config("brightness", "light.lamp"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert calls == []
        assert engine.attribute_desired_value() is None
        await engine.async_test_enforce()
        await hass.async_block_till_done()
        assert calls == []
        assert skips == ["source_value_unavailable"]
        assert engine.current_status() != STATUS_ENFORCING
    finally:
        await engine.async_unload()


def test_normalize_kelvin_float_strings():
    assert _normalize_kelvin("3000.0") == 3000
    assert _normalize_kelvin(2999.6) == 2999
    assert _normalize_kelvin("inf") is None
    assert _normalize_kelvin(float("inf")) is None
    assert _normalize_kelvin("nan") is None
