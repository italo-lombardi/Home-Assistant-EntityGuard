"""Pickers offer only what the target DEVICE can do (decisions 9/12/13).

NEW-2: the attribute picker is filtered by the target's capability attributes
(supported_features / supported_color_modes): fan percentage needs SET_SPEED,
light brightness / rgb_color / color_temp_kelvin need a matching colour mode,
media_player volume_level needs VOLUME_SET, climate temperature needs
TARGET_TEMPERATURE.
S12: the TARGET-state picker offers climate `off` only with TURN_OFF and
water_heater `off` only with ON_OFF (the trigger picker is unfiltered: an
observed `off` is a valid trigger whatever the device can be told to do).
S11: cover `stopped` is never offered (HA never reports it).
A target with no state yet keeps the domain-level offer; a saved rule's own
attribute stays offered on edit (existing rules untouched).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.light import ColorMode
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.water_heater import WaterHeaterEntityFeature
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard.const import (
    CONF_ATTRIBUTE,
    CONF_DELAY_SECONDS,
    CONF_ENTRY_TYPE,
    CONF_MODE,
    CONF_RULE_NAME,
    CONF_SAFETY_ACKNOWLEDGED,
    CONF_TARGET_ENTITIES,
    CONF_TARGET_STATE,
    CONF_TRIGGER_STATES,
    DOMAIN,
    ENTRY_TYPE_RULE,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
)

SF = "supported_features"
SCM = "supported_color_modes"


@pytest.fixture(autouse=True)
def _no_setup():
    with (
        patch(
            "custom_components.entity_guard.async_setup_entry",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "custom_components.entity_guard._async_install_card",
            new_callable=AsyncMock,
        ),
    ):
        yield


async def _rule_step(hass: HomeAssistant, targets: list[str], mode: str):
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {CONF_RULE_NAME: "Cap", CONF_TARGET_ENTITIES: targets, CONF_MODE: mode},
    )


def _options(res: Any, key: str) -> list[str]:
    return res["data_schema"].schema[key].config["options"]


def _entry(hass: HomeAssistant, **rule: Any) -> MockConfigEntry:
    e = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
            "rule_id": "uid-cap",
            CONF_RULE_NAME: "Cap",
            "flags": [],
            "debounce_enabled": False,
            "debounce_seconds": 60,
            "max_enforcements_per_minute": 10,
            CONF_SAFETY_ACKNOWLEDGED: True,
            CONF_DELAY_SECONDS: 0,
            **rule,
        },
        title="Cap",
    )
    e.add_to_hass(hass)
    return e


async def _open(hass: HomeAssistant, entry: MockConfigEntry, step: str):
    res = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": step}
    )


# --------------------------------------------------------------------- NEW-2


@pytest.mark.parametrize(
    ("entity_id", "attrs", "expected"),
    [
        # on/off-only light: nothing settable (brightness/colour all dropped)
        ("light.relay", {SCM: [ColorMode.ONOFF]}, None),
        ("light.dim", {SCM: [ColorMode.BRIGHTNESS]}, ["brightness"]),
        (
            "light.ct",
            {SCM: [ColorMode.COLOR_TEMP]},
            ["brightness", "color_temp_kelvin"],
        ),
        ("light.hs", {SCM: [ColorMode.HS]}, ["brightness", "rgb_color"]),
        (
            "light.full",
            {SCM: [ColorMode.COLOR_TEMP, ColorMode.RGB]},
            ["brightness", "rgb_color", "color_temp_kelvin"],
        ),
        ("fan.relay", {SF: FanEntityFeature.TURN_ON}, None),
        ("fan.speed", {SF: FanEntityFeature.SET_SPEED}, ["percentage"]),
        ("media_player.dumb", {SF: MediaPlayerEntityFeature.PLAY}, None),
        (
            "media_player.amp",
            {SF: MediaPlayerEntityFeature.VOLUME_SET},
            ["volume_level"],
        ),
        ("climate.fixed", {SF: ClimateEntityFeature.TURN_OFF}, None),
        (
            "climate.tstat",
            {SF: ClimateEntityFeature.TARGET_TEMPERATURE},
            ["temperature"],
        ),
        # water_heater temperature → water_heater.set_temperature (decision 2)
        ("water_heater.dumb", {SF: WaterHeaterEntityFeature.ON_OFF}, None),
        (
            "water_heater.boiler",
            {SF: WaterHeaterEntityFeature.TARGET_TEMPERATURE},
            ["temperature"],
        ),
    ],
)
async def test_create_attribute_picker_filtered_by_capability(
    hass: HomeAssistant, entity_id: str, attrs: dict, expected: list[str] | None
):
    hass.states.async_set(entity_id, "on", attrs)
    res = await _rule_step(hass, [entity_id], MODE_FIXED_ATTRIBUTE)
    if expected is None:
        assert res["step_id"] == "rule"
        assert res["errors"] == {CONF_MODE: "attribute_invalid_for_target"}
    else:
        assert res["step_id"] == "attribute"
        assert _options(res, CONF_ATTRIBUTE) == expected


async def test_create_attribute_picker_union_over_capable_targets(
    hass: HomeAssistant,
):
    hass.states.async_set("fan.relay", "on", {SF: 0})
    hass.states.async_set("light.dim", "on", {SCM: [ColorMode.BRIGHTNESS]})
    res = await _rule_step(hass, ["fan.relay", "light.dim"], MODE_FIXED_ATTRIBUTE)
    assert _options(res, CONF_ATTRIBUTE) == ["brightness"]


async def test_create_attribute_picker_unloaded_target_keeps_domain_offer(
    hass: HomeAssistant,
):
    # No state yet (or unavailable): don't hide anything.
    hass.states.async_set("fan.offline", "unavailable", {})
    res = await _rule_step(hass, ["light.never"], MODE_FIXED_ATTRIBUTE)
    assert _options(res, CONF_ATTRIBUTE) == [
        "brightness",
        "rgb_color",
        "color_temp_kelvin",
    ]
    res = await _rule_step(hass, ["fan.offline"], MODE_FIXED_ATTRIBUTE)
    assert _options(res, CONF_ATTRIBUTE) == ["percentage"]


async def test_create_dynamic_attribute_picker_filtered(hass: HomeAssistant):
    hass.states.async_set("light.dim", "on", {SCM: [ColorMode.BRIGHTNESS]})
    res = await _rule_step(hass, ["light.dim"], MODE_DYNAMIC_ATTRIBUTE)
    assert res["step_id"] == "dynamic_attribute_params"
    assert _options(res, CONF_ATTRIBUTE) == ["brightness"]


async def test_create_water_heater_temperature_rule_completes(hass: HomeAssistant):
    hass.states.async_set(
        "water_heater.boiler",
        "eco",
        {SF: WaterHeaterEntityFeature.TARGET_TEMPERATURE, "temperature": 40},
    )
    res = await _rule_step(hass, ["water_heater.boiler"], MODE_FIXED_ATTRIBUTE)
    flow_id = res["flow_id"]
    res = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_ATTRIBUTE: "temperature"}
    )
    assert res["step_id"] == "attribute_params"
    res = await hass.config_entries.flow.async_configure(
        flow_id,
        {"operator": "gt", "threshold": 0, "target_value": 50, CONF_DELAY_SECONDS: 0},
    )
    while res["type"] == "form":
        assert not res.get("errors"), res
        res = await hass.config_entries.flow.async_configure(flow_id, {})
    assert res["type"] == "create_entry"
    assert res["data"][CONF_ATTRIBUTE] == "temperature"
    assert res["data"][CONF_TARGET_ENTITIES] == ["water_heater.boiler"]


async def test_create_water_heater_unloaded_keeps_temperature_offer(
    hass: HomeAssistant,
):
    res = await _rule_step(hass, ["water_heater.never"], MODE_FIXED_ATTRIBUTE)
    assert _options(res, CONF_ATTRIBUTE) == ["temperature"]
    res = await _rule_step(hass, ["water_heater.never"], MODE_DYNAMIC_ATTRIBUTE)
    assert res["step_id"] == "dynamic_attribute_params"
    assert _options(res, CONF_ATTRIBUTE) == ["temperature"]


async def test_create_dynamic_water_heater_temperature_filtered(hass: HomeAssistant):
    hass.states.async_set("water_heater.dumb", "eco", {SF: 0})
    res = await _rule_step(hass, ["water_heater.dumb"], MODE_DYNAMIC_ATTRIBUTE)
    assert res["errors"] == {CONF_MODE: "attribute_invalid_for_target"}
    hass.states.async_set(
        "water_heater.boiler", "eco", {SF: WaterHeaterEntityFeature.TARGET_TEMPERATURE}
    )
    res = await _rule_step(hass, ["water_heater.boiler"], MODE_DYNAMIC_ATTRIBUTE)
    assert _options(res, CONF_ATTRIBUTE) == ["temperature"]


@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_edit_water_heater_temperature_offered(hass: HomeAssistant, mode: str):
    hass.states.async_set(
        "water_heater.boiler", "eco", {SF: WaterHeaterEntityFeature.TARGET_TEMPERATURE}
    )
    extra = (
        {"operator": "gt", "threshold": 0, "target_value": 50}
        if mode == MODE_FIXED_ATTRIBUTE
        else {"source_entity": "sensor.src", "source_value_from": "state"}
    )
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["water_heater.boiler"],
            CONF_MODE: mode,
            CONF_ATTRIBUTE: "temperature",
            **extra,
        },
    )
    res = await _open(hass, e, "edit_mode")
    step = (
        "edit_attribute"
        if mode == MODE_FIXED_ATTRIBUTE
        else "edit_dynamic_attribute_params"
    )
    assert res["step_id"] == step
    assert _options(res, CONF_ATTRIBUTE) == ["temperature"]


async def test_edit_attribute_picker_filtered_but_keeps_saved_attribute(
    hass: HomeAssistant,
):
    # Saved before the filter: rgb_color on a brightness-only light stays offered
    # (and preselected); the other incapable colour attribute is hidden.
    hass.states.async_set("light.dim", "on", {SCM: [ColorMode.BRIGHTNESS]})
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["light.dim"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "rgb_color",
            "operator": "!=",
            "target_value": [255, 0, 0],
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_attribute"
    key = next(k for k in res["data_schema"].schema if k == CONF_ATTRIBUTE)
    assert res["data_schema"].schema[key].config["options"] == [
        "brightness",
        "rgb_color",
    ]
    assert key.default() == "rgb_color"


async def test_edit_dynamic_attribute_picker_filtered_but_keeps_saved(
    hass: HomeAssistant,
):
    hass.states.async_set("fan.relay", "on", {SF: 0})
    hass.states.async_set("light.dim", "on", {SCM: [ColorMode.BRIGHTNESS]})
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["fan.relay", "light.dim"],
            CONF_MODE: MODE_DYNAMIC_ATTRIBUTE,
            CONF_ATTRIBUTE: "percentage",
            "source_entity": "sensor.src",
            "source_value_from": "state",
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_dynamic_attribute_params"
    assert _options(res, CONF_ATTRIBUTE) == ["percentage", "brightness"]


# --------------------------------------------------------------------- S12


@pytest.mark.parametrize(
    ("entity_id", "state", "attrs", "off_offered"),
    [
        ("climate.tstat", "heat", {SF: ClimateEntityFeature.TARGET_TEMPERATURE}, False),
        ("climate.tstat", "heat", {SF: ClimateEntityFeature.TURN_OFF}, True),
        ("water_heater.boiler", "eco", {SF: 0}, False),
        ("water_heater.boiler", "eco", {SF: WaterHeaterEntityFeature.ON_OFF}, True),
        ("water_heater.boiler", "unavailable", {}, True),
    ],
)
async def test_create_target_state_off_needs_off_feature(
    hass: HomeAssistant, entity_id: str, state: str, attrs: dict, off_offered: bool
):
    hass.states.async_set(entity_id, state, attrs)
    res = await _rule_step(hass, [entity_id], MODE_FIXED_STATE)
    assert res["step_id"] == "state"
    assert ("off" in _options(res, CONF_TARGET_STATE)) is off_offered
    # An observed `off` is still a valid trigger.
    assert "off" in _options(res, CONF_TRIGGER_STATES)


async def test_edit_target_state_off_needs_off_feature(hass: HomeAssistant):
    hass.states.async_set("climate.tstat", "heat", {SF: 0})
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["climate.tstat"],
            CONF_MODE: MODE_FIXED_STATE,
            CONF_TRIGGER_STATES: ["cool"],
            CONF_TARGET_STATE: "heat",
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_state"
    assert "off" not in _options(res, CONF_TARGET_STATE)
    assert "off" in _options(res, CONF_TRIGGER_STATES)


_CLIMATE_BOTH = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
_FOLLOW_CASES = [
    ("climate.tstat", "heat", {SF: 0}, False),
    ("climate.tstat", "heat", {SF: ClimateEntityFeature.TURN_OFF}, False),
    ("climate.tstat", "heat", {SF: ClimateEntityFeature.TURN_ON}, False),
    ("climate.tstat", "heat", {SF: _CLIMATE_BOTH}, True),
    ("water_heater.boiler", "eco", {SF: 0}, False),
    ("water_heater.boiler", "eco", {SF: WaterHeaterEntityFeature.ON_OFF}, True),
    # no capability attributes to judge → keep the offer
    ("water_heater.boiler", "unavailable", {}, True),
    ("climate.never", None, {}, True),
]


@pytest.mark.parametrize(("entity_id", "state", "attrs", "accepted"), _FOLLOW_CASES)
async def test_create_follow_target_needs_on_and_off(
    hass: HomeAssistant, entity_id: str, state, attrs: dict, accepted: bool
):
    if state is not None:
        hass.states.async_set(entity_id, state, attrs)
    res = await _rule_step(hass, [entity_id], MODE_DYNAMIC_STATE)
    if accepted:
        assert res["step_id"] == "dynamic_state_params"
    else:
        assert res["step_id"] == "rule"
        assert res["errors"] == {CONF_MODE: "follow_target_no_on_off"}


async def test_create_follow_mixed_targets_rejects_any_incapable(
    hass: HomeAssistant,
):
    # Follow drives EVERY target both ways: one incapable target fails the rule.
    hass.states.async_set("light.ok", "on")
    hass.states.async_set("climate.tstat", "heat", {SF: ClimateEntityFeature.TURN_OFF})
    res = await _rule_step(hass, ["light.ok", "climate.tstat"], MODE_DYNAMIC_STATE)
    assert res["errors"] == {CONF_MODE: "follow_target_no_on_off"}


async def test_fixed_state_climate_without_on_off_still_accepted(hass: HomeAssistant):
    hass.states.async_set("climate.tstat", "heat", {SF: 0})
    res = await _rule_step(hass, ["climate.tstat"], MODE_FIXED_STATE)
    assert res["step_id"] == "state"


@pytest.mark.parametrize(("entity_id", "state", "attrs", "accepted"), _FOLLOW_CASES)
async def test_edit_follow_targets_need_on_and_off(
    hass: HomeAssistant, entity_id: str, state, attrs: dict, accepted: bool
):
    if state is not None:
        hass.states.async_set(entity_id, state, attrs)
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["light.ok"],
            CONF_MODE: MODE_DYNAMIC_STATE,
            "source_entity": "input_boolean.src",
            "follow_invert": False,
        },
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: [entity_id]}
    )
    if accepted:  # saved, or on to the safety re-ack (climate / water_heater)
        assert not res.get("errors")
        assert res.get("step_id") != "edit_entities"
    else:
        assert res["step_id"] == "edit_entities"
        assert res["errors"] == {CONF_TARGET_ENTITIES: "follow_target_no_on_off"}


# --------------------------------------------------------------------- S11


async def test_cover_stopped_not_offered(hass: HomeAssistant):
    res = await _rule_step(hass, ["cover.garage"], MODE_FIXED_STATE)
    assert "stopped" not in _options(res, CONF_TARGET_STATE)
    assert "stopped" not in _options(res, CONF_TRIGGER_STATES)


# ------------------------------------------------- default target state (S12 follow-up)


def _default(res: Any, key: str) -> Any:
    """The default the form pre-fills for `key` (what the UI submits untouched)."""
    return next(k for k in res["data_schema"].schema if k == key).default()


@pytest.mark.parametrize(
    ("entity_id", "state", "attrs", "want"),
    [
        # `off` dropped by the capability filter → first reachable state, not `off`
        (
            "climate.tstat",
            "heat",
            {SF: ClimateEntityFeature.TARGET_TEMPERATURE},
            "heat",
        ),
        ("water_heater.boiler", "eco", {SF: 0}, None),
        # `off` offered → unchanged default
        ("climate.tstat", "heat", {SF: ClimateEntityFeature.TURN_OFF}, "off"),
        ("water_heater.boiler", "eco", {SF: WaterHeaterEntityFeature.ON_OFF}, "off"),
        ("light.lamp", "on", {}, "off"),
    ],
)
async def test_create_default_target_state_is_always_offered(
    hass: HomeAssistant, entity_id: str, state: str, attrs: dict, want: str | None
):
    hass.states.async_set(entity_id, state, attrs)
    res = await _rule_step(hass, [entity_id], MODE_FIXED_STATE)
    options = _options(res, CONF_TARGET_STATE)
    default = _default(res, CONF_TARGET_STATE)
    assert default in options
    # Submitting the form untouched must not save an unreachable target.
    submitted = res["data_schema"]({CONF_TRIGGER_STATES: ["cool"]})
    assert submitted[CONF_TARGET_STATE] == default
    assert default == want if want is not None else default != "off"


async def test_edit_default_target_state_without_saved_value(hass: HomeAssistant):
    hass.states.async_set("climate.tstat", "heat", {SF: 0})
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["climate.tstat"],
            CONF_MODE: MODE_FIXED_STATE,
            CONF_TRIGGER_STATES: ["cool"],
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert "off" not in _options(res, CONF_TARGET_STATE)
    assert _default(res, CONF_TARGET_STATE) in _options(res, CONF_TARGET_STATE)


async def test_edit_keeps_saved_target_state_even_if_not_offered(hass: HomeAssistant):
    """User config is intent: a saved `off` stays the default, filter or not."""
    hass.states.async_set("climate.tstat", "heat", {SF: 0})
    e = _entry(
        hass,
        **{
            CONF_TARGET_ENTITIES: ["climate.tstat"],
            CONF_MODE: MODE_FIXED_STATE,
            CONF_TRIGGER_STATES: ["cool"],
            CONF_TARGET_STATE: "off",
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert _default(res, CONF_TARGET_STATE) == "off"
