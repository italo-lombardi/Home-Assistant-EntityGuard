"""Target/mode gates and per-domain safety acknowledgement.

F-014: attribute modes need a target that supports a settable attribute — no
NUMERIC_ATTRIBUTES fallback; rejected where mode + targets are chosen together.
F-015: options edit_entities validates the NEW target list against the rule's mode
(source not a target) and hides the source; when the new targets support
attributes but not the stored one, it redirects to the attribute choice offering
the NEW targets' attributes.
SAFE-1: acknowledgement is tracked per safety domain; adding a new safety domain
re-asks, legacy bool-only rules keep their current domains acknowledged, and a
removed domain's acknowledgement is pruned on save (re-adding re-asks).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard.const import (
    CONF_ATTRIBUTE,
    CONF_DELAY_SECONDS,
    CONF_ENTRY_TYPE,
    CONF_FOLLOW_INVERT,
    CONF_MODE,
    CONF_RULE_NAME,
    CONF_SAFETY_ACKNOWLEDGED,
    CONF_SOURCE_ENTITY,
    CONF_SOURCE_VALUE_FROM,
    CONF_TARGET_ENTITIES,
    CONF_TARGET_STATE,
    CONF_TRIGGER_STATES,
    DOMAIN,
    ENTRY_TYPE_RULE,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
    SOURCE_VALUE_FROM_ATTRIBUTE,
    SOURCE_VALUE_FROM_STATE,
)

ACK_DOMAINS = "safety_acknowledged_domains"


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


def _entry(hass: HomeAssistant, name: str, **rule: Any) -> MockConfigEntry:
    data = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": f"uid-{name}",
        CONF_RULE_NAME: name,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        CONF_SAFETY_ACKNOWLEDGED: False,
        **rule,
    }
    e = MockConfigEntry(domain=DOMAIN, data=data, title=name)
    e.add_to_hass(hass)
    return e


async def _open(hass: HomeAssistant, entry: MockConfigEntry, step: str):
    res = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": step}
    )


async def _create_rule_step(hass: HomeAssistant, targets: list[str], mode: str):
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {CONF_RULE_NAME: "Gate", CONF_TARGET_ENTITIES: targets, CONF_MODE: mode},
    )


# ---------------------------------------------------------------------------
# F-014 — attribute modes need a target with a settable attribute
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_create_attribute_mode_on_switch_rejected_at_rule_step(
    hass: HomeAssistant, mode: str
):
    res = await _create_rule_step(hass, ["switch.heater"], mode)
    assert res["type"] is FlowResultType.FORM
    assert res["step_id"] == "rule"
    assert res["errors"] == {CONF_MODE: "attribute_invalid_for_target"}


async def test_create_attribute_mode_mixed_targets_offers_only_real_attributes(
    hass: HomeAssistant,
):
    # switch + fan → only fan's percentage; no brightness/volume/temperature filler.
    res = await _create_rule_step(
        hass, ["switch.heater", "fan.desk"], MODE_FIXED_ATTRIBUTE
    )
    assert res["step_id"] == "attribute"
    sel = res["data_schema"].schema[CONF_ATTRIBUTE]
    assert sel.config["options"] == ["percentage"]


async def test_create_state_mode_on_switch_unaffected(hass: HomeAssistant):
    res = await _create_rule_step(hass, ["switch.heater"], MODE_FIXED_STATE)
    assert res["step_id"] == "state"


async def test_edit_attribute_legacy_switch_brightness_cannot_keep_brightness(
    hass: HomeAssistant,
):
    # Saved before F-014 (fallback offered brightness for a switch).
    e = _entry(
        hass,
        "LegacySwitchBri",
        **{
            CONF_TARGET_ENTITIES: ["switch.heater"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            "operator": "<",
            "threshold": 10,
            "target_value": 100,
            CONF_DELAY_SECONDS: 0,
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_attribute"
    assert res["errors"] == {"base": "attribute_invalid_for_target"}
    assert CONF_ATTRIBUTE not in res["data_schema"].schema
    res = await hass.config_entries.options.async_configure(res["flow_id"], {})
    assert res["step_id"] == "edit_attribute"
    assert res["errors"] == {"base": "attribute_invalid_for_target"}
    assert e.options == {}


async def test_edit_attribute_stale_attribute_not_reinjected(hass: HomeAssistant):
    # Targets now a fan; the stored brightness is no longer offered/preselected.
    e = _entry(
        hass,
        "FanStaleBri",
        **{
            CONF_TARGET_ENTITIES: ["fan.desk"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            "operator": "<",
            "threshold": 10,
            "target_value": 100,
            CONF_DELAY_SECONDS: 0,
        },
    )
    res = await _open(hass, e, "edit_mode")
    assert res["step_id"] == "edit_attribute"
    key = next(k for k in res["data_schema"].schema if k == CONF_ATTRIBUTE)
    assert res["data_schema"].schema[key].config["options"] == ["percentage"]
    assert key.default() == "percentage"


# ---------------------------------------------------------------------------
# F-015 — edit_entities validates the new targets against the rule's mode
# ---------------------------------------------------------------------------


def _follow_entry(hass: HomeAssistant, name: str, mode: str, **extra: Any):
    return _entry(
        hass,
        name,
        **{
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: mode,
            CONF_SOURCE_ENTITY: "light.src",
            CONF_FOLLOW_INVERT: False,
            CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_STATE,
            CONF_DELAY_SECONDS: 0,
            **extra,
        },
    )


@pytest.mark.parametrize("mode", [MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE])
async def test_edit_entities_follow_hides_and_rejects_source(
    hass: HomeAssistant, mode: str
):
    e = _follow_entry(hass, f"Hide{mode}", mode, **{CONF_ATTRIBUTE: "brightness"})
    res = await _open(hass, e, "edit_entities")
    sel = res["data_schema"].schema[CONF_TARGET_ENTITIES]
    assert sel.config["exclude_entities"] == ["light.src"]
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            res["flow_id"], {CONF_TARGET_ENTITIES: ["light.bedroom", "light.src"]}
        )
    assert e.options == {}


def test_target_mode_error_source_in_targets():
    # Defence behind the picker exclusion (hand-edited / legacy options).
    from custom_components.entity_guard.config_flow import _target_mode_error

    rule = {CONF_MODE: MODE_DYNAMIC_STATE, CONF_SOURCE_ENTITY: "light.src"}
    assert _target_mode_error(rule, ["light.src"]) == "source_in_targets"
    assert _target_mode_error(rule, ["light.bedroom"]) is None


async def test_edit_entities_fixed_attribute_to_switch_rejected(hass: HomeAssistant):
    e = _entry(
        hass,
        "BriToSwitch",
        **{
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            CONF_DELAY_SECONDS: 0,
        },
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["switch.heater"]}
    )
    assert res["step_id"] == "edit_entities"
    assert res["errors"] == {CONF_TARGET_ENTITIES: "attribute_invalid_for_target"}
    assert e.options == {}


async def test_edit_entities_dynamic_attribute_redirects_to_attribute_choice(
    hass: HomeAssistant,
):
    # fan supports an attribute (percentage) but not the stored brightness →
    # the params step offers the NEW targets' attributes instead of rejecting.
    e = _follow_entry(
        hass, "BriToFan", MODE_DYNAMIC_ATTRIBUTE, **{CONF_ATTRIBUTE: "brightness"}
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["fan.desk"]}
    )
    assert res["step_id"] == "edit_dynamic_attribute_params"
    assert res["errors"] == {"base": "stored_attribute_unsupported"}
    assert res["description_placeholders"]["attribute"] == "brightness"
    key = next(k for k in res["data_schema"].schema if k == CONF_ATTRIBUTE)
    assert res["data_schema"].schema[key].config["options"] == ["percentage"]
    assert key.default() == "percentage"
    assert e.options == {}
    defaults = {
        k.schema: k.default()
        for k in res["data_schema"].schema
        if callable(getattr(k, "default", None))
    }
    res = await hass.config_entries.options.async_configure(res["flow_id"], defaults)
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_ENTITIES] == ["fan.desk"]
    assert e.options[CONF_ATTRIBUTE] == "percentage"


async def test_edit_entities_fixed_attribute_redirects_to_attribute_choice(
    hass: HomeAssistant,
):
    # light → fan: fan has a settable attribute (percentage), not brightness.
    e = _entry(
        hass,
        "FixedBriToFan",
        **{
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            "operator": "<",
            "threshold": 10.0,
            "target_value": 100.0,
            CONF_DELAY_SECONDS: 0,
        },
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["fan.desk"]}
    )
    assert res["step_id"] == "edit_attribute"
    assert res["errors"] == {"base": "stored_attribute_unsupported"}
    assert res["description_placeholders"]["attribute"] == "brightness"
    assert res["data_schema"].schema[CONF_ATTRIBUTE].config["options"] == ["percentage"]
    assert e.options == {}
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ATTRIBUTE: "percentage"}
    )
    assert res["step_id"] == "edit_attribute_params"
    assert e.options == {}
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"operator": "lt", "threshold": 10, "target_value": 50}
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_ENTITIES] == ["fan.desk"]
    assert e.options[CONF_ATTRIBUTE] == "percentage"
    assert e.options["target_value"] == 50


async def test_edit_entities_redirect_after_safety_reask(hass: HomeAssistant):
    # light → climate: new safety domain re-asked first, then the attribute
    # choice offers climate's temperature (stored brightness unsupported).
    e = _entry(
        hass,
        "BriToClimate",
        **{
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            "operator": "<",
            "threshold": 10.0,
            "target_value": 100.0,
            CONF_DELAY_SECONDS: 0,
        },
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["climate.hall"]}
    )
    assert res["step_id"] == "edit_safety"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_SAFETY_ACKNOWLEDGED: True}
    )
    assert res["step_id"] == "edit_attribute"
    assert res["data_schema"].schema[CONF_ATTRIBUTE].config["options"] == [
        "temperature"
    ]
    assert e.options == {}
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ATTRIBUTE: "temperature"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"operator": "lt", "threshold": 18, "target_value": 21}
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_ENTITIES] == ["climate.hall"]
    assert e.options[CONF_ATTRIBUTE] == "temperature"
    assert e.options[ACK_DOMAINS] == ["climate"]


async def test_edit_entities_valid_new_targets_saved(hass: HomeAssistant):
    e = _follow_entry(
        hass, "BriAddLight", MODE_DYNAMIC_ATTRIBUTE, **{CONF_ATTRIBUTE: "brightness"}
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["light.bedroom", "light.hall"]}
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_ENTITIES] == ["light.bedroom", "light.hall"]


# ---------------------------------------------------------------------------
# SAFE-1 — per-domain safety acknowledgement
# ---------------------------------------------------------------------------


def _safety_entry(hass: HomeAssistant, name: str, *, legacy: bool) -> MockConfigEntry:
    rule: dict[str, Any] = {
        CONF_TARGET_ENTITIES: ["cover.garage"],
        CONF_MODE: MODE_FIXED_STATE,
        CONF_TRIGGER_STATES: ["open"],
        CONF_TARGET_STATE: "closed",
        CONF_DELAY_SECONDS: 0,
        CONF_SAFETY_ACKNOWLEDGED: True,
    }
    if not legacy:
        rule[ACK_DOMAINS] = ["cover"]
    return _entry(hass, name, **rule)


async def test_create_safety_ack_stores_domains(hass: HomeAssistant):
    res = await _create_rule_step(
        hass, ["lock.front", "cover.garage"], MODE_FIXED_STATE
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {CONF_TRIGGER_STATES: ["unlocked"], CONF_TARGET_STATE: "locked"},
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {"add_flags": False, "custom_rate_limit": False, "add_debounce": False},
    )
    assert res["step_id"] == "safety"
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"], {CONF_SAFETY_ACKNOWLEDGED: True}
    )
    res = await hass.config_entries.flow.async_configure(res["flow_id"], {})
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert res["data"][CONF_SAFETY_ACKNOWLEDGED] is True
    assert res["data"][ACK_DOMAINS] == ["cover", "lock"]


@pytest.mark.parametrize("legacy", [False, True])
async def test_edit_entities_new_safety_domain_reasks(
    hass: HomeAssistant, legacy: bool
):
    e = _safety_entry(hass, f"CoverAddLock{legacy}", legacy=legacy)
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["cover.garage", "lock.front"]}
    )
    assert res["step_id"] == "edit_safety"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_SAFETY_ACKNOWLEDGED: True}
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_ENTITIES] == ["cover.garage", "lock.front"]
    assert e.options[ACK_DOMAINS] == ["cover", "lock"]


@pytest.mark.parametrize("legacy", [False, True])
async def test_edit_entities_same_safety_domain_no_reask(
    hass: HomeAssistant, legacy: bool
):
    # Legacy bool-only rule: its current domain (cover) counts as acknowledged.
    e = _safety_entry(hass, f"CoverAddCover{legacy}", legacy=legacy)
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["cover.garage", "cover.gate"]}
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_TARGET_ENTITIES] == ["cover.garage", "cover.gate"]
    assert e.options[ACK_DOMAINS] == ["cover"]


async def test_edit_entities_reask_declined_saves_nothing(hass: HomeAssistant):
    e = _safety_entry(hass, "CoverAddLockDecline", legacy=False)
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["cover.garage", "lock.front"]}
    )
    assert res["step_id"] == "edit_safety"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_SAFETY_ACKNOWLEDGED: False}
    )
    assert res["errors"] == {CONF_SAFETY_ACKNOWLEDGED: "safety_not_acknowledged"}
    assert e.options == {}
    hass.config_entries.options.async_abort(res["flow_id"])
    assert e.options == {}
    assert e.data[CONF_TARGET_ENTITIES] == ["cover.garage"]


@pytest.mark.parametrize("legacy", [False, True])
async def test_edit_entities_removed_safety_domain_is_pruned_and_reasked(
    hass: HomeAssistant, legacy: bool
):
    # SAFE-1: removing lock drops its acknowledgement; re-adding re-asks.
    rule: dict[str, Any] = {
        CONF_TARGET_ENTITIES: ["cover.garage", "lock.front"],
        CONF_MODE: MODE_FIXED_STATE,
        CONF_TRIGGER_STATES: ["open"],
        CONF_TARGET_STATE: "closed",
        CONF_DELAY_SECONDS: 0,
        CONF_SAFETY_ACKNOWLEDGED: True,
    }
    if not legacy:
        rule[ACK_DOMAINS] = ["cover", "lock"]
    e = _entry(hass, f"PruneLock{legacy}", **rule)
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["cover.garage"]}
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[ACK_DOMAINS] == ["cover"]

    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["cover.garage", "lock.front"]}
    )
    assert res["step_id"] == "edit_safety"


async def test_failed_redirect_submit_does_not_repeat_base_error(hass: HomeAssistant):
    # The "stored attribute unsupported" base error explains the redirect on the
    # FIRST render only. A submit that fails for another reason must show that
    # reason, not replay the base error (which would also hide the field error).
    hass.states.async_set("switch.plug", "on")  # a source with no attributes
    e = _follow_entry(
        hass, "BriToFanRetry", MODE_DYNAMIC_ATTRIBUTE, **{CONF_ATTRIBUTE: "brightness"}
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["fan.desk"]}
    )
    assert res["step_id"] == "edit_dynamic_attribute_params"
    assert res["errors"] == {"base": "stored_attribute_unsupported"}

    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SOURCE_ENTITY: "switch.plug",
            CONF_ATTRIBUTE: "percentage",
            CONF_DELAY_SECONDS: 0,
            CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
        },
    )
    assert res["step_id"] == "edit_dynamic_attribute_params"
    assert res["errors"] == {CONF_SOURCE_VALUE_FROM: "source_has_no_attributes"}
    assert e.options == {}


async def test_edit_entities_fixed_attribute_redirect_clamps_prefill_to_range(
    hass: HomeAssistant,
):
    # brightness 128 (0-255) is not a fan percentage (0-100): the redirect
    # pre-fill is clamped into the new attribute's range, and the untouched
    # form saves the in-range values.
    e = _entry(
        hass,
        "FixedBriToFanRange",
        **{
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            "operator": "lt",
            "threshold": 200.0,
            "target_value": 128.0,
            CONF_DELAY_SECONDS: 0,
        },
    )
    res = await _open(hass, e, "edit_entities")
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_TARGET_ENTITIES: ["fan.desk"]}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ATTRIBUTE: "percentage"}
    )
    assert res["step_id"] == "edit_attribute_params"
    defaults = {k.schema: k.default() for k in res["data_schema"].schema}
    assert defaults["threshold"] == 100
    assert defaults["target_value"] == 100
    res = await hass.config_entries.options.async_configure(res["flow_id"], {})
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert e.options[CONF_ATTRIBUTE] == "percentage"
    assert e.options["threshold"] == 100
    assert e.options["target_value"] == 100
