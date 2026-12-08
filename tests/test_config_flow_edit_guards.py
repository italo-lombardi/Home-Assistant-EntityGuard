"""Config/options-flow edit guards.

P-023: saving the options flow keeps runtime slider/switch writes made while it
was open (merge only the keys the flow changed over the LIVE options).
F-041: condition match_state rejects unavailable/unknown (forbidden_state).
F-042: switching an rgb/kelvin rule to a numeric attribute pre-fills numeric 0s.
Kelvin: switching a numeric rule to color_temp_kelvin clamps the pre-fill.
NEW-3: changing a follow rule's source drops the old source's stored attribute.
Round-2 #2: edit_dynamic_attribute_params on a legacy switch+brightness rule.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.entity_guard.const import (
    CONF_ATTRIBUTE,
    CONF_DEBOUNCE_ENABLED,
    CONF_DELAY_SECONDS,
    CONF_ENTRY_TYPE,
    CONF_FLAG_ENTITY,
    CONF_FLAG_MATCH_STATE,
    CONF_FOLLOW_INVERT,
    CONF_MODE,
    CONF_OPERATOR,
    CONF_RULE_NAME,
    CONF_SOURCE_ATTRIBUTE,
    CONF_SOURCE_ENTITY,
    CONF_SOURCE_VALUE_FROM,
    CONF_TARGET_ENTITIES,
    CONF_TARGET_VALUE,
    CONF_THRESHOLD,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_RULE,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
    SOURCE_VALUE_FROM_ATTRIBUTE,
)


def _rule(hass: HomeAssistant, name: str, **rule: Any) -> MockConfigEntry:
    data = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": f"uid-{name}",
        CONF_RULE_NAME: name,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
        CONF_DELAY_SECONDS: 0,
        **rule,
    }
    e = MockConfigEntry(domain=DOMAIN, data=data, title=name, unique_id=f"uid-{name}")
    e.add_to_hass(hass)
    return e


async def _open(hass: HomeAssistant, entry: MockConfigEntry, step: str):
    res = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": step}
    )


@pytest.fixture
def no_setup():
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


# ---------------------------------------------------------------------------
# P-023 — live slider/switch writes survive a later options-flow save
# ---------------------------------------------------------------------------


async def test_options_save_keeps_live_slider_and_switch_writes(hass: HomeAssistant):
    hub = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB}, title="Hub"
    )
    hub.add_to_hass(hass)
    e = _rule(
        hass,
        "Live",
        **{
            CONF_TARGET_ENTITIES: ["light.test"],
            CONF_MODE: MODE_FIXED_STATE,
            "trigger_states": ["on"],
            "target_state": "off",
        },
    )
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        assert await hass.config_entries.async_setup(hub.entry_id)
        await hass.async_block_till_done()

        # Configure opens (snapshot taken) ...
        res = await hass.config_entries.options.async_init(e.entry_id)
        flow_id = res["flow_id"]
        # ... then the user moves the slider and flips the switch (card / other tab).
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.live_delay_seconds", "value": 30},
            blocking=True,
        )
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.live_debounce_enabled"},
            blocking=True,
        )
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        await hass.async_block_till_done()
        assert e.options[CONF_DELAY_SECONDS] == 30
        assert e.options[CONF_DEBOUNCE_ENABLED] is True

        # Back in the still-open flow: rename only, save.
        res = await hass.config_entries.options.async_configure(
            flow_id, {"next_step_id": "edit_basics"}
        )
        res = await hass.config_entries.options.async_configure(
            flow_id, {CONF_RULE_NAME: "Live renamed"}
        )
        await hass.async_block_till_done()

    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_RULE_NAME] == "Live renamed"
    assert e.options[CONF_DELAY_SECONDS] == 30
    assert e.options[CONF_DEBOUNCE_ENABLED] is True


async def test_options_save_still_writes_the_edited_key(hass: HomeAssistant, no_setup):
    # The flow's own edit wins over the live value for the key it changed.
    e = _rule(
        hass,
        "Own",
        **{
            CONF_TARGET_ENTITIES: ["light.test"],
            CONF_MODE: MODE_FIXED_STATE,
            "trigger_states": ["on"],
            "target_state": "off",
        },
    )
    res = await _open(hass, e, "edit_advanced")
    hass.config_entries.async_update_entry(e, options={"debounce_seconds": 5})
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_DEBOUNCE_ENABLED: True,
            "debounce_seconds": 120,
            "rate_limit_enabled": True,
            "max_enforcements_per_minute": 10,
            "verify_enabled": False,
        },
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options["debounce_seconds"] == 120
    assert e.options[CONF_DEBOUNCE_ENABLED] is True


# ---------------------------------------------------------------------------
# F-041 — conditions can't match unavailable/unknown
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["unavailable", "Unknown"])
async def test_create_condition_forbidden_state_rejected(
    hass: HomeAssistant, no_setup, bad: str
):
    res = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_RULE_NAME: "Cond",
            CONF_TARGET_ENTITIES: ["light.test"],
            CONF_MODE: MODE_FIXED_STATE,
        },
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"], {"trigger_states": ["on"], "target_state": "off"}
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {"add_flags": True, "custom_rate_limit": False, "add_debounce": False},
    )
    assert res["step_id"] == "flags"
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {CONF_FLAG_ENTITY: "sensor.router", CONF_FLAG_MATCH_STATE: bad},
    )
    assert res["step_id"] == "flags"
    assert res["errors"] == {CONF_FLAG_MATCH_STATE: "forbidden_state"}


@pytest.mark.parametrize("action", ["add", "replace"])
async def test_edit_condition_forbidden_state_rejected(
    hass: HomeAssistant, no_setup, action: str
):
    e = _rule(
        hass,
        f"EditCond{action}",
        **{
            CONF_TARGET_ENTITIES: ["light.test"],
            CONF_MODE: MODE_FIXED_STATE,
            "trigger_states": ["on"],
            "target_state": "off",
        },
    )
    res = await _open(hass, e, "edit_flags")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_FLAG_ENTITY: "sensor.router",
            CONF_FLAG_MATCH_STATE: "unknown",
            "action": action,
        },
    )
    assert res["step_id"] == "edit_flags"
    assert res["errors"] == {CONF_FLAG_MATCH_STATE: "forbidden_state"}
    assert e.options == {}


# ---------------------------------------------------------------------------
# F-042 — color → numeric attribute pre-fills valid numbers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("attr", "value", "target_default"),
    # A kelvin 3000 target is a real number, but not a brightness: clamped to 255.
    [("rgb_color", [255, 0, 0], 0), ("color_temp_kelvin", 3000, 255)],
)
async def test_edit_color_rule_to_brightness_prefills_numbers(
    hass: HomeAssistant, no_setup, attr: str, value: Any, target_default: Any
):
    # Only real numbers pre-fill (an int kelvin target is one); None/list → 0.
    e = _rule(
        hass,
        f"Color{attr}",
        **{
            CONF_TARGET_ENTITIES: ["light.test"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: attr,
            CONF_OPERATOR: None,
            CONF_THRESHOLD: None,
            CONF_TARGET_VALUE: value,
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_attribute"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ATTRIBUTE: "brightness"}
    )
    assert res["step_id"] == "edit_attribute_params"
    defaults = {k.schema: k.default() for k in res["data_schema"].schema}
    assert defaults[CONF_THRESHOLD] == 0
    assert defaults[CONF_TARGET_VALUE] == target_default
    # Submitting the untouched form saves instead of failing schema validation.
    res = await hass.config_entries.options.async_configure(res["flow_id"], {})
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_ATTRIBUTE] == "brightness"
    assert e.options[CONF_THRESHOLD] == 0
    assert e.options[CONF_TARGET_VALUE] == target_default


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (128.0, 2000),
        (128, 2000),
        (9000, 6500),
        (3000, 3000),
        # A non-finite stored number (hand-crafted API call) must not crash the
        # form: int(nan) raises ValueError, int(inf) OverflowError. Falls back to 2700.
        (float("nan"), 2700),
        (float("inf"), 2700),
        (float("-inf"), 2700),
    ],
)
async def test_edit_numeric_rule_to_kelvin_prefill_clamped(
    hass: HomeAssistant, no_setup, value: Any, expected: int
):
    # A brightness target (128) is not a colour temperature: pre-fill is clamped
    # into MIN/MAX_COLOR_TEMP_KELVIN so the untouched form is valid.
    e = _rule(
        hass,
        f"Bri{value!r}",
        **{
            CONF_TARGET_ENTITIES: ["light.test"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            CONF_OPERATOR: "<",
            CONF_THRESHOLD: 10.0,
            CONF_TARGET_VALUE: value,
        },
    )
    res = await _open(hass, e, "edit_mode")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ATTRIBUTE: "color_temp_kelvin"}
    )
    assert res["step_id"] == "edit_attribute_params"
    defaults = {k.schema: k.default() for k in res["data_schema"].schema}
    assert defaults[CONF_TARGET_VALUE] == expected
    res = await hass.config_entries.options.async_configure(res["flow_id"], {})
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_VALUE] == expected


# ---------------------------------------------------------------------------
# NEW-3 — a new source doesn't inherit the old source's stored attribute
# ---------------------------------------------------------------------------


def _attr_follow(hass: HomeAssistant, name: str, mode: str) -> MockConfigEntry:
    extra = {CONF_ATTRIBUTE: "brightness"} if mode == MODE_DYNAMIC_ATTRIBUTE else {}
    return _rule(
        hass,
        name,
        **{
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: mode,
            CONF_SOURCE_ENTITY: "light.src",
            CONF_FOLLOW_INVERT: False,
            CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
            CONF_SOURCE_ATTRIBUTE: "brightness",
            **extra,
        },
    )


def _params(mode: str, source: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        CONF_SOURCE_ENTITY: source,
        CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
        CONF_DELAY_SECONDS: 0,
    }
    if mode == MODE_DYNAMIC_ATTRIBUTE:
        out[CONF_ATTRIBUTE] = "brightness"
    else:
        out.update(
            {CONF_FOLLOW_INVERT: False, "delay_on_seconds": 0, "delay_off_seconds": 0}
        )
        del out[CONF_DELAY_SECONDS]
    return out


@pytest.mark.parametrize("mode", [MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE])
async def test_edit_source_without_stored_attribute_errors(
    hass: HomeAssistant, no_setup, mode: str
):
    hass.states.async_set("switch.plug", "on", {"friendly_name": "Plug"})
    await hass.async_block_till_done()
    e = _attr_follow(hass, f"NoAttr{mode}", mode)
    res = await _open(hass, e, "edit_mode")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], _params(mode, "switch.plug")
    )
    assert res["step_id"] == f"edit_{mode}_params"
    assert res["errors"] == {CONF_SOURCE_VALUE_FROM: "source_has_no_attributes"}
    assert e.options == {}


@pytest.mark.parametrize("mode", [MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE])
async def test_edit_source_pick_offers_only_new_source_attributes(
    hass: HomeAssistant, no_setup, mode: str
):
    hass.states.async_set("sensor.lux", "12", {"illuminance": 12})
    await hass.async_block_till_done()
    e = _attr_follow(hass, f"NewAttr{mode}", mode)
    res = await _open(hass, e, "edit_mode")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], _params(mode, "sensor.lux")
    )
    assert res["step_id"] == "edit_source_attribute_pick"
    key = next(iter(res["data_schema"].schema))
    options = [o["value"] for o in res["data_schema"].schema[key].config["options"]]
    assert options == ["illuminance"]
    # No stale pre-selection either (default absent → vol.UNDEFINED).
    assert key.default is vol.UNDEFINED


# ---------------------------------------------------------------------------
# Round-2 #2 — edit_dynamic_attribute_params on a legacy switch+brightness rule
# ---------------------------------------------------------------------------


async def test_edit_dynamic_attribute_legacy_switch_brightness_errors(
    hass: HomeAssistant, no_setup
):
    e = _rule(
        hass,
        "LegacyDynSwitch",
        **{
            CONF_TARGET_ENTITIES: ["switch.heater"],
            CONF_MODE: MODE_DYNAMIC_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            CONF_SOURCE_ENTITY: "light.src",
            CONF_SOURCE_VALUE_FROM: "state",
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_dynamic_attribute_params"
    assert res["errors"] == {"base": "attribute_invalid_for_target"}
    assert CONF_ATTRIBUTE not in res["data_schema"].schema
    res = await hass.config_entries.options.async_configure(res["flow_id"], {})
    assert res["step_id"] == "edit_dynamic_attribute_params"
    assert res["errors"] == {"base": "attribute_invalid_for_target"}
    assert e.options == {}


def test_stored_attribute_unsupported_string_has_attribute_placeholder():
    import json
    from pathlib import Path

    strings = json.loads(
        (
            Path(__file__).parent.parent / "custom_components/entity_guard/strings.json"
        ).read_text(encoding="utf-8")
    )
    for section in ("config", "options"):
        assert (
            "{attribute}" in strings[section]["error"]["stored_attribute_unsupported"]
        )
