"""Follow-rule 'Read value from' flow regressions.

F-004: the options edit forms pre-select the STORED value_from, so submitting the
pre-filled form unchanged keeps an attribute-sourced rule attribute-sourced.

F-013: a source with no followable attributes is rejected on the params step
(error on source_value_from) instead of dead-ending on an empty pick screen.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard.const import (
    CONF_ATTRIBUTE,
    CONF_ENTRY_TYPE,
    CONF_FOLLOW_INVERT,
    CONF_MODE,
    CONF_RULE_NAME,
    CONF_SOURCE_ATTRIBUTE,
    CONF_SOURCE_ENTITY,
    CONF_SOURCE_VALUE_FROM,
    CONF_TARGET_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_RULE,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    SOURCE_VALUE_FROM_ATTRIBUTE,
    SOURCE_VALUE_FROM_STATE,
)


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


def _form_defaults(result: Any) -> dict[str, Any]:
    """What the user submits by pressing Submit on an untouched form: every
    field's schema default (or suggested value), read from the returned schema."""
    out: dict[str, Any] = {}
    for key in result["data_schema"].schema:
        if key.default is not vol.UNDEFINED:
            out[key.schema] = key.default()
        elif "suggested_value" in (key.description or {}):
            out[key.schema] = key.description["suggested_value"]
    return out


def _attr_sourced_entry(hass: HomeAssistant, mode: str) -> MockConfigEntry:
    data = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": f"uid-{mode}",
        CONF_RULE_NAME: f"Mirror {mode}",
        CONF_TARGET_ENTITIES: ["light.bedroom"],
        CONF_MODE: mode,
        CONF_SOURCE_ENTITY: "light.src",
        CONF_FOLLOW_INVERT: False,
        CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
        CONF_SOURCE_ATTRIBUTE: "brightness",
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
    }
    if mode == MODE_DYNAMIC_ATTRIBUTE:
        data[CONF_ATTRIBUTE] = "brightness"
    e = MockConfigEntry(domain=DOMAIN, data=data, title=data[CONF_RULE_NAME])
    e.add_to_hass(hass)
    return e


async def _open_edit_params(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    res = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "edit_mode"}
    )


# ---------------------------------------------------------------- F-004


@pytest.mark.parametrize("mode", [MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE])
async def test_edit_unchanged_form_keeps_attribute_source(
    hass: HomeAssistant, mode: str
):
    hass.states.async_set("light.src", "on", {"brightness": 150})
    await hass.async_block_till_done()
    entry = _attr_sourced_entry(hass, mode)

    res = await _open_edit_params(hass, entry)
    assert res["step_id"] == f"edit_{mode}_params"
    defaults = _form_defaults(res)
    assert defaults[CONF_SOURCE_VALUE_FROM] == SOURCE_VALUE_FROM_ATTRIBUTE

    res = await hass.config_entries.options.async_configure(res["flow_id"], defaults)
    # Pick screen pre-selects the stored attribute; submit it untouched too.
    assert res["step_id"] == "edit_source_attribute_pick"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], _form_defaults(res)
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SOURCE_VALUE_FROM] == SOURCE_VALUE_FROM_ATTRIBUTE
    assert entry.options[CONF_SOURCE_ATTRIBUTE] == "brightness"


# ---------------------------------------------------------------- F-013


async def _begin(hass: HomeAssistant, mode: str) -> Any:
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_RULE_NAME: f"NoAttr {mode}",
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: mode,
        },
    )


def _params_input(mode: str, source: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        CONF_SOURCE_ENTITY: source,
        CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
    }
    if mode == MODE_DYNAMIC_ATTRIBUTE:
        out[CONF_ATTRIBUTE] = "brightness"
    else:
        out[CONF_FOLLOW_INVERT] = False
    return out


def _set_sources(hass: HomeAssistant) -> None:
    # Only noise attributes → nothing followable.
    hass.states.async_set(
        "switch.plug", "on", {"friendly_name": "Plug", "icon": "mdi:power"}
    )
    hass.states.async_set("sensor.lux", "12", {"battery_level": 80})


@pytest.mark.parametrize("mode", [MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE])
async def test_create_no_followable_attributes_errors_on_value_from(
    hass: HomeAssistant, mode: str
):
    _set_sources(hass)
    await hass.async_block_till_done()
    res = await _begin(hass, mode)
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"], _params_input(mode, "switch.plug")
    )
    assert res["type"] == FlowResultType.FORM
    assert res["step_id"] == f"{mode}_params"
    assert res["errors"] == {CONF_SOURCE_VALUE_FROM: "source_has_no_attributes"}

    # Same form, a source WITH attributes → proceeds to the pick screen.
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"], _params_input(mode, "sensor.lux")
    )
    assert res["step_id"] == "source_attribute_pick"
    assert res["errors"] in (None, {})


@pytest.mark.parametrize("mode", [MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE])
async def test_edit_no_followable_attributes_errors_on_value_from(
    hass: HomeAssistant, mode: str
):
    _set_sources(hass)
    await hass.async_block_till_done()
    entry = _attr_sourced_entry(hass, mode)
    # State-sourced rule: nothing stored to inject into the pick list.
    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_STATE,
            CONF_SOURCE_ATTRIBUTE: None,
        },
    )
    res = await _open_edit_params(hass, entry)
    form = {**_form_defaults(res), **_params_input(mode, "switch.plug")}
    res = await hass.config_entries.options.async_configure(res["flow_id"], form)
    assert res["type"] == FlowResultType.FORM
    assert res["step_id"] == f"edit_{mode}_params"
    assert res["errors"] == {CONF_SOURCE_VALUE_FROM: "source_has_no_attributes"}

    form[CONF_SOURCE_ENTITY] = "sensor.lux"
    res = await hass.config_entries.options.async_configure(res["flow_id"], form)
    assert res["step_id"] == "edit_source_attribute_pick"
    assert res["errors"] in (None, {})
