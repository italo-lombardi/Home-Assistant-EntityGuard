"""i18n cleanup locks: ENUM state labels (F-029), icon coverage (F-055),
localized source-attribute picker (F-067) and the conditions placeholder
(F-068). Each drives the real HA path (translation loader, platform setup,
config/options flow) rather than reading a helper in isolation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard import (
    binary_sensor,
    button,
    number,
    sensor,
    switch,
)
from custom_components.entity_guard.const import (
    CONF_ENTRY_TYPE,
    CONF_FOLLOW_INVERT,
    CONF_MODE,
    CONF_RULE_NAME,
    CONF_SOURCE_ATTRIBUTE,
    CONF_SOURCE_ENTITY,
    CONF_SOURCE_VALUE_FROM,
    CONF_TARGET_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_RULE,
    MODE_DYNAMIC_STATE,
    MODE_FIXED_STATE,
    SOURCE_VALUE_FROM_ATTRIBUTE,
    SOURCE_VALUE_FROM_STATE,
)
from custom_components.entity_guard.models import parse_rule_config
from custom_components.entity_guard.rule_engine import RuleEngine

PKG = Path(__file__).parent.parent / "custom_components" / "entity_guard"
LANGUAGES = sorted(p.stem for p in (PKG / "translations").glob("*.json"))


@pytest.fixture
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


def _rule_entry(hass: HomeAssistant, name: str, **extra) -> MockConfigEntry:
    data = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": f"uid-{name}",
        CONF_RULE_NAME: name,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "verify_enabled": True,
        **extra,
    }
    entry = MockConfigEntry(domain=DOMAIN, data=data, title=name)
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {}).setdefault("engines", {})[entry.entry_id] = (
        RuleEngine(hass, parse_rule_config(entry), MagicMock(), lambda: True, entry)
    )
    return entry


# ---------------------------------------------------------------------------
# F-029: ENUM sensor state labels, loaded the way HA's frontend loads them
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
async def test_enum_sensor_states_translated(hass: HomeAssistant, language: str):
    """F-029: every ENUM option of the status/safety_status sensors has a state
    label, loaded the way HA's frontend loads them."""
    entry = _rule_entry(
        hass,
        "Enum",
        target_entities=["cover.garage"],
        mode=MODE_FIXED_STATE,
        trigger_states=["open"],
        target_state="closed",
        delay_seconds=0,
    )
    engine = hass.data[DOMAIN]["engines"][entry.entry_id]
    loaded = await async_get_translations(hass, language, "entity", {DOMAIN})
    prefix = f"component.{DOMAIN}.entity.sensor"
    for ent in (
        sensor.EntityGuardStatusSensor(entry, engine),
        sensor.EntityGuardSafetyStatusSensor(entry, engine),
    ):
        key = ent.translation_key
        assert ent.options
        missing = [o for o in ent.options if f"{prefix}.{key}.state.{o}" not in loaded]
        assert not missing, f"{language}: {key} state labels missing: {missing}"


# ---------------------------------------------------------------------------
# F-055: icons.json covers exactly the translation_keys the platforms ship
# ---------------------------------------------------------------------------


async def test_icons_cover_every_shipped_translation_key(hass: HomeAssistant):
    entries = [
        # Fixed rule on a safety domain with verify: safety_status, delay_seconds,
        # verify switch and all three verify twins.
        _rule_entry(
            hass,
            "Fixed",
            target_entities=["cover.garage"],
            mode=MODE_FIXED_STATE,
            trigger_states=["open"],
            target_state="closed",
            delay_seconds=0,
            safety_acknowledged=True,
        ),
        # Follow rule: per-direction delay sliders.
        _rule_entry(
            hass,
            "Follow",
            target_entities=["light.a"],
            mode=MODE_DYNAMIC_STATE,
            source_entity="binary_sensor.motion",
            source_value_from=SOURCE_VALUE_FROM_STATE,
        ),
    ]
    hub = MockConfigEntry(domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB})
    hub.add_to_hass(hass)

    shipped: set[tuple[str, str]] = set()
    for platform in (binary_sensor, button, number, sensor, switch):
        name = platform.__name__.rsplit(".", 1)[-1]
        for entry in (*entries, hub):
            added: list = []
            await platform.async_setup_entry(hass, entry, added.extend)
            shipped |= {(name, e.translation_key) for e in added}

    icons = json.loads((PKG / "icons.json").read_text(encoding="utf-8"))["entity"]
    declared = {(p, k) for p, keys in icons.items() for k in keys}
    assert sorted(shipped - declared) == [], "entities without an icon"
    assert sorted(declared - shipped) == [], "icons for no shipped entity"


# ---------------------------------------------------------------------------
# F-067: the source-attribute picker resolves known labels via translations
# ---------------------------------------------------------------------------


def _pick_selector_config(result: dict) -> dict:
    (sel,) = result["data_schema"].schema.values()
    return sel.config


@pytest.mark.usefixtures("_no_setup")
async def test_create_source_attribute_pick_is_translated(hass: HomeAssistant):
    hass.states.async_set("light.src", "on", {"brightness": 120, "battery_level": 5})
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_RULE_NAME: "PickI18n",
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_DYNAMIC_STATE,
        },
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_SOURCE_ENTITY: "light.src",
            CONF_FOLLOW_INVERT: False,
            CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
        },
    )
    assert res["step_id"] == "source_attribute_pick"
    config = _pick_selector_config(res)
    # HA's frontend prefers selector.attribute.options.<value> over the explicit
    # label, so known attributes read in the user's language; unknown live
    # attributes keep the prettified label as the fallback.
    assert config.get("translation_key") == "attribute"
    labels = {o["value"]: o["label"] for o in config["options"]}
    assert labels["battery_level"] == "Battery level"


@pytest.mark.usefixtures("_no_setup")
async def test_edit_source_attribute_pick_is_translated(hass: HomeAssistant):
    hass.states.async_set("light.src", "on", {"brightness": 120})
    entry = _rule_entry(
        hass,
        "EditPick",
        target_entities=["light.bedroom"],
        mode=MODE_DYNAMIC_STATE,
        source_entity="light.src",
        source_value_from=SOURCE_VALUE_FROM_ATTRIBUTE,
        **{CONF_SOURCE_ATTRIBUTE: "brightness"},
    )
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "edit_mode"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SOURCE_ENTITY: "light.src",
            CONF_FOLLOW_INVERT: False,
            CONF_SOURCE_VALUE_FROM: SOURCE_VALUE_FROM_ATTRIBUTE,
        },
    )
    assert res["step_id"] == "edit_source_attribute_pick"
    assert _pick_selector_config(res).get("translation_key") == "attribute"


# ---------------------------------------------------------------------------
# F-068: no hard-coded English "(none)" in the conditions placeholder
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_no_setup")
async def test_create_flags_step_empty_summary_not_english(hass: HomeAssistant):
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_RULE_NAME: "NoFlags",
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_STATE,
        },
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {"trigger_states": ["on"], "target_state": "off", "delay_seconds": 0},
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {"add_flags": True, "custom_rate_limit": False, "add_debounce": False},
    )
    assert res["step_id"] == "flags"
    assert res["description_placeholders"]["summary"] == "—"


@pytest.mark.usefixtures("_no_setup")
async def test_options_edit_flags_empty_summary_not_english(hass: HomeAssistant):
    entry = _rule_entry(
        hass,
        "EditNoFlags",
        target_entities=["light.bedroom"],
        mode=MODE_FIXED_STATE,
        trigger_states=["on"],
        target_state="off",
        delay_seconds=0,
    )
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "edit_flags"}
    )
    assert res["step_id"] == "edit_flags"
    assert res["description_placeholders"]["summary"] == "—"
