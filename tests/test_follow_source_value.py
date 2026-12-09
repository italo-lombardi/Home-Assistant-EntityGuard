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


def _set_bad_source(hass, entity_id, bad):
    """Publish an unusable source value. A state is always a string; an int too
    big for float() (OverflowError, not ValueError) can only arrive as an
    ATTRIBUTE, so it returns the config overrides that read it from there."""
    if isinstance(bad, int):
        hass.states.async_set(entity_id, "on", {"v": bad})
        return {
            "source_value_from": SOURCE_VALUE_FROM_ATTRIBUTE,
            "source_attribute": "v",
        }
    hass.states.async_set(entity_id, bad)
    return {}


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


@pytest.mark.parametrize("bad", ["inf", "-inf", "nan", "bright", 10**400])
async def test_unusable_int_source_skips_not_stuck(hass: HomeAssistant, bad):
    """'inf'/'nan'/non-numeric for an int kwarg → no command, a forced run skips
    with source_value_unavailable, and the rule never strands in ENFORCING.

    Pre-fix the raw string went out and failed the real schema
    (service_call_failed) on both the sweep and the forced run.
    """
    calls = async_mock_service(hass, "light", "turn_on", schema=LIGHT_SCHEMA)
    skips = await _skips(hass)
    source = _set_bad_source(hass, "input_number.level", bad)
    hass.states.async_set("light.lamp", "on", {"brightness": 50})
    engine = _engine(hass, _attr_config("brightness", "light.lamp", **source))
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


# ------------------------------------------------------- 0.6.0 follow-up: values


async def test_dynamic_brightness_missing_target_attr_holds(hass: HomeAssistant):
    """DA-4: an ON light with no brightness attribute holds silently (like fixed
    numeric) — no command per tick; once it publishes a different value, one call.
    Pre-fix the None compared unequal and every tick re-sent."""
    calls = async_mock_service(hass, "light", "turn_on")
    skips = await _skips(hass)
    hass.states.async_set("input_number.level", "128")
    hass.states.async_set("light.lamp", "on")  # on, no brightness
    engine = _engine(hass, _attr_config("brightness", "light.lamp"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp"})
        await hass.async_block_till_done()
        assert calls == []
        assert skips == []
        hass.states.async_set("light.lamp", "on", {"brightness": 50})
        await hass.async_block_till_done()
        assert [c.data["brightness"] for c in calls] == [128]
    finally:
        await engine.async_unload()


async def test_dynamic_rgb_missing_target_attr_holds(hass: HomeAssistant):
    """DA-4: an ON light with no rgb_color (e.g. in colour-temp mode) holds silently."""
    calls = async_mock_service(hass, "light", "turn_on")
    skips = await _skips(hass)
    hass.states.async_set("sensor.colour", "x", {"rgb": [255, 0, 0]})
    hass.states.async_set("light.strip", "on")  # on, no rgb_color
    engine = _engine(
        hass,
        _attr_config(
            "rgb_color",
            "light.strip",
            source="sensor.colour",
            source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
            source_attribute="rgb",
        ),
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert calls == []
        assert skips == []
        hass.states.async_set("light.strip", "on", {"rgb_color": [0, 255, 0]})
        await hass.async_block_till_done()
        assert [tuple(c.data["rgb_color"]) for c in calls] == [(255, 0, 0)]
    finally:
        await engine.async_unload()


@pytest.mark.parametrize("offline", ["unavailable", "unknown"])
async def test_dynamic_colour_unavailable_light_skips(hass: HomeAssistant, offline):
    """DA-9: a Follow colour rule on an offline light skips light_unavailable, the
    same as a fixed colour rule (BEHAVIOR 'color rule only'). Pre-fix: silent."""
    calls = async_mock_service(hass, "light", "turn_on")
    skips = await _skips(hass)
    hass.states.async_set("sensor.colour", "x", {"rgb": [255, 0, 0]})
    hass.states.async_set("light.strip", offline)
    engine = _engine(
        hass,
        _attr_config(
            "rgb_color",
            "light.strip",
            source="sensor.colour",
            source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
            source_attribute="rgb",
        ),
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert calls == []
        assert skips == ["light_unavailable"]
        assert engine.target_compliance() == {"light.strip": None}
    finally:
        await engine.async_unload()


async def test_dynamic_numeric_unavailable_target_stays_silent(hass: HomeAssistant):
    """DA-9 control: a Follow numeric rule on an offline light stays silent."""
    calls = async_mock_service(hass, "light", "turn_on")
    skips = await _skips(hass)
    hass.states.async_set("input_number.level", "128")
    hass.states.async_set("light.lamp", "unavailable")
    engine = _engine(hass, _attr_config("brightness", "light.lamp"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert calls == []
        assert skips == []
    finally:
        await engine.async_unload()


@pytest.mark.parametrize(
    ("attribute", "target", "service", "target_state"),
    [
        ("volume_level", "media_player.tv", "media_player.volume_set", "on"),
        ("temperature", "climate.living", "climate.set_temperature", "heat"),
    ],
)
@pytest.mark.parametrize("bad", ["inf", "-inf", "nan", "playing", 10**400])
async def test_unusable_float_source_holds(
    hass: HomeAssistant, attribute, target, service, target_state, bad
):
    """DA-7: volume_level / temperature with a non-numeric / inf / nan source hold
    quietly like the int attrs; a forced run skips source_value_unavailable.
    Pre-fix the raw string was sent (HA rejects it → ERROR after 3)."""
    domain, name = service.split(".")
    calls = async_mock_service(hass, domain, name)
    skips = await _skips(hass)
    source = _set_bad_source(hass, "input_text.level", bad)
    hass.states.async_set(target, target_state, {attribute: 0.2})
    engine = _engine(
        hass, _attr_config(attribute, target, source="input_text.level", **source)
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert calls == []
        assert engine.attribute_desired_value() is None
        await engine.async_test_enforce()
        await hass.async_block_till_done()
        assert calls == []
        assert skips == ["source_value_unavailable"]
    finally:
        await engine.async_unload()


@pytest.mark.parametrize(
    ("source_state", "attrs"),
    [
        ("red", {}),  # State text: never a colour
        ("255,0,0", {}),
        ("x", {"rgb": [255, 0]}),  # wrong shape
        ("x", {"rgb": [0.5, 0.5]}),
        ("x", {"rgb": "red"}),
    ],
)
async def test_unusable_rgb_source_holds(hass: HomeAssistant, source_state, attrs):
    """DA-8: a Follow rgb_color rule whose source value is not a 3-number colour
    holds quietly; a forced run skips source_value_unavailable. Pre-fix the raw
    value was sent and failed the real light schema."""
    calls = async_mock_service(hass, "light", "turn_on", schema=LIGHT_SCHEMA)
    skips = await _skips(hass)
    hass.states.async_set("sensor.colour", source_state, attrs)
    hass.states.async_set("light.strip", "on", {"rgb_color": [0, 255, 0]})
    overrides = (
        {"source_value_from": SOURCE_VALUE_FROM_ATTRIBUTE, "source_attribute": "rgb"}
        if attrs
        else {}
    )
    engine = _engine(
        hass,
        _attr_config("rgb_color", "light.strip", source="sensor.colour", **overrides),
    )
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


async def test_rgb_source_normalised_passes_real_schema(hass: HomeAssistant):
    """DA-8: a usable rgb source (list of floats) is normalised once and sent as
    ints the real light schema accepts."""
    calls = async_mock_service(hass, "light", "turn_on", schema=LIGHT_SCHEMA)
    hass.states.async_set("sensor.colour", "x", {"rgb": [255.0, 0.0, 0.0]})
    hass.states.async_set("light.strip", "on", {"rgb_color": [0, 255, 0]})
    engine = _engine(
        hass,
        _attr_config(
            "rgb_color",
            "light.strip",
            source="sensor.colour",
            source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
            source_attribute="rgb",
        ),
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [tuple(c.data["rgb_color"]) for c in calls] == [(255, 0, 0)]
    finally:
        await engine.async_unload()


@pytest.mark.parametrize(
    "action", ["heating", "cooling", "drying", "fan", "preheating", "defrosting"]
)
async def test_follow_hvac_action_attribute_running_is_on(hass: HomeAssistant, action):
    """S9: a source ATTRIBUTE word for an actively-running device (hvac_action
    heating/…) is ON; idle turns the target back OFF. Pre-fix every one read OFF."""
    on = async_mock_service(hass, "switch", "turn_on")
    off = async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("climate.living", "heat", {"hvac_action": action})
    hass.states.async_set("switch.pump", "off")
    engine = _engine(
        hass,
        _config(
            source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
            source_attribute="hvac_action",
        ),
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["entity_id"] for c in on] == ["switch.pump"]
        hass.states.async_set("switch.pump", "on")
        hass.states.async_set("climate.living", "heat", {"hvac_action": "idle"})
        await hass.async_block_till_done()
        assert [c.data["entity_id"] for c in off] == ["switch.pump"]
    finally:
        await engine.async_unload()


async def test_follow_state_path_running_word_unchanged(hass: HomeAssistant):
    """S9 scope: the source STATE path keeps FOLLOW_ON_STATES — a sensor STATE
    'heating' still reads OFF (the extra words are attribute-only)."""
    on = async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("sensor.mode", "heating")
    hass.states.async_set("switch.pump", "off")
    engine = _engine(hass, _config(source_entity="sensor.mode"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert engine.follow_desired_on() is False
        assert on == []
    finally:
        await engine.async_unload()


_FAILED = {"outcome": "failed", "reason": "service_call_failed", "error": "boom"}


@pytest.mark.parametrize("suppressed", [False, True])
async def test_latched_outcome_kept_while_follow_source_offline(
    hass: HomeAssistant, suppressed
):
    """S8 (dynamic_state): a failed target outcome is not reset to ok while the
    source is offline (target not judged); it clears once the source is back and
    the target matches. Covers the not-triggered and the suppressed paths."""
    async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("binary_sensor.motion", "on")
    hass.states.async_set("switch.pump", "on")
    engine = _engine(hass, _config(source_entity="binary_sensor.motion"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        if suppressed:
            engine.state.suppressed_until = dt_util.now() + timedelta(hours=1)
        engine.state.target_outcomes["switch.pump"] = {
            **_FAILED,
            "at": dt_util.now(),
        }
        hass.states.async_set("binary_sensor.motion", "unavailable")
        await hass.async_block_till_done()
        hass.states.async_set("switch.pump", "on", {"tick": 1})
        await hass.async_block_till_done()
        assert engine.state.target_outcomes["switch.pump"]["outcome"] == "failed"
        hass.states.async_set("binary_sensor.motion", "on")
        await hass.async_block_till_done()
        hass.states.async_set("switch.pump", "on", {"tick": 2})
        await hass.async_block_till_done()
        assert engine.state.target_outcomes["switch.pump"]["outcome"] == "ok"
    finally:
        await engine.async_unload()


async def test_latched_outcome_kept_while_attribute_source_missing(
    hass: HomeAssistant,
):
    """S8 (dynamic_attribute): source value missing → the failed outcome stays;
    back and matching → clears to ok."""
    async_mock_service(hass, "light", "turn_on")
    hass.states.async_set("sensor.level", "x", {"lvl": 128})
    hass.states.async_set("light.lamp", "on", {"brightness": 128})
    engine = _engine(
        hass,
        _attr_config(
            "brightness",
            "light.lamp",
            source="sensor.level",
            source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
            source_attribute="lvl",
        ),
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        engine.state.target_outcomes["light.lamp"] = {**_FAILED, "at": dt_util.now()}
        hass.states.async_set("sensor.level", "x", {})
        await hass.async_block_till_done()
        hass.states.async_set("light.lamp", "on", {"brightness": 128, "tick": 1})
        await hass.async_block_till_done()
        assert engine.state.target_outcomes["light.lamp"]["outcome"] == "failed"
        hass.states.async_set("sensor.level", "x", {"lvl": 128})
        await hass.async_block_till_done()
        assert engine.state.target_outcomes["light.lamp"]["outcome"] == "ok"
    finally:
        await engine.async_unload()
