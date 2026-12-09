"""F-068: the summary / current-state lines of the config and options flow are
translated per line (`exceptions.<key>.message` templates, raw values only as
placeholders) and follow the system language, English where a key is missing.
Each test drives the real flow + HA's translation loader."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import translation
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard.config_flow import _build_summary, _t
from custom_components.entity_guard.const import (
    CONF_ENTRY_TYPE,
    CONF_MODE,
    CONF_RULE_NAME,
    CONF_TARGET_ENTITIES,
    DEFAULT_LOOP_SUPPRESS_MINUTES,
    DOMAIN,
    ENTRY_TYPE_RULE,
    MODE_FIXED_STATE,
)

from .flow_texts import EN_TEXTS

PKG = Path(__file__).parent.parent / "custom_components" / "entity_guard"
_PREFIX = f"component.{DOMAIN}.exceptions."


def _line(language: str, key: str, **placeholders: object) -> str:
    """The `key` template of `language` straight from its translation file."""
    data = json.loads((PKG / "translations" / f"{language}.json").read_text("utf-8"))
    return data["exceptions"][key]["message"].format(**placeholders)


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


async def _begin(hass: HomeAssistant):
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_RULE_NAME: "Garage",
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_STATE,
        },
    )


async def _to_step(hass: HomeAssistant, toggles: dict[str, bool]):
    res = await _begin(hass)
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {"trigger_states": ["on"], "target_state": "off", "delay_seconds": 0},
    )
    return await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            "add_flags": False,
            "custom_rate_limit": False,
            "add_debounce": False,
            **toggles,
        },
    )


async def _to_preview(hass: HomeAssistant):
    res = await _to_step(hass, {"add_debounce": True})
    assert res["step_id"] == "advanced"
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"], {"debounce_seconds": 30}
    )
    assert res["step_id"] == "preview"
    return res


async def test_preview_summary_follows_system_language(hass, _no_setup):
    hass.config.language = "de"
    summary = (await _to_preview(hass))["description_placeholders"]["summary"]

    expected = [
        _line("de", "summary_name", name="Garage"),
        _line("de", "summary_delay_immediate", delay=0),
        _line("de", "summary_conditions_none"),
        _line("de", "summary_debounce", seconds=30),
        _line("de", "summary_loop", minutes=DEFAULT_LOOP_SUPPRESS_MINUTES, rate=10),
    ]
    for line in expected:
        assert line in summary
    # Not the English templates (the German ones must really differ).
    assert _t(EN_TEXTS, "summary_conditions_none") not in summary
    assert _t(EN_TEXTS, "summary_debounce", seconds=30) not in summary


async def test_english_summary_is_unchanged(hass, _no_setup):
    summary = (await _to_preview(hass))["description_placeholders"]["summary"]
    assert "**Name:** Garage" in summary
    assert "**Rule:** when state is `on` → force `off`" in summary
    assert "**Delay:** 0s (immediate)" in summary
    assert "**Conditions:** none" in summary
    assert "**Debounce:** 30s" in summary
    assert "**Loop protection:** auto-suppress for 15 min above 10/min" in summary


async def test_options_menu_summary_follows_system_language(hass, _no_setup):
    hass.config.language = "fr"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Garage",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
            "rule_id": "uid-garage",
            CONF_RULE_NAME: "Garage",
            CONF_TARGET_ENTITIES: ["light.bedroom"],
            CONF_MODE: MODE_FIXED_STATE,
            "trigger_states": ["on"],
            "target_state": "off",
            "delay_seconds": 0,
            "flags": [],
            "debounce_enabled": False,
            "max_enforcements_per_minute": 10,
        },
    )
    entry.add_to_hass(hass)
    res = await hass.config_entries.options.async_init(entry.entry_id)
    summary = res["description_placeholders"]["summary"]

    assert _line("fr", "summary_conditions_none") in summary
    assert (
        _line(
            "fr",
            "summary_loop",
            minutes=DEFAULT_LOOP_SUPPRESS_MINUTES,
            rate=10,
        )
        in summary
    )
    assert _t(EN_TEXTS, "summary_conditions_none") not in summary


async def test_current_state_hint_follows_system_language(hass, _no_setup):
    hass.config.language = "es"
    hass.states.async_set("input_boolean.night", "on")
    res = await _to_step(hass, {"add_flags": True})
    assert res["step_id"] == "flags"
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            "entity": "input_boolean.night",
            "match_state": "on",
            "add_another": True,
        },
    )
    assert res["step_id"] == "flags"
    assert res["description_placeholders"]["current_state"] == _line(
        "es", "state_hint", entity_id="input_boolean.night", state="on"
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            "entity": "input_boolean.ghost",
            "match_state": "on",
            "add_another": True,
        },
    )
    assert res["description_placeholders"]["current_state"] == _line(
        "es", "state_hint_missing", entity_id="input_boolean.ghost"
    )


async def test_missing_locale_key_falls_back_to_english(hass, _no_setup):
    """A locale carrying only some keys renders the rest from English. A made-up
    language code keeps HA's (cross-test shared) translation cache clean."""
    hass.config.language = "zz"
    real = translation._load_translations_files_by_language

    def _partial_locale(files):
        loaded = real(files)
        loaded["zz"] = {
            DOMAIN: {"exceptions": {"summary_name": {"message": "ZZ-NAME {name}"}}}
        }
        return loaded

    with patch.object(
        translation, "_load_translations_files_by_language", _partial_locale
    ):
        summary = (await _to_preview(hass))["description_placeholders"]["summary"]

    assert "ZZ-NAME Garage" in summary
    assert _t(EN_TEXTS, "summary_conditions_none") in summary
    assert _t(EN_TEXTS, "summary_debounce", seconds=30) in summary


def test_every_line_key_is_used_and_defined():
    """Render every branch with a sentinel template per key: the keys the code
    uses are exactly the summary_* / state_hint* keys strings.json defines."""
    from custom_components.entity_guard.config_flow import _current_state_hint
    from custom_components.entity_guard.const import (
        CONF_ATTRIBUTE,
        CONF_DEBOUNCE_ENABLED,
        CONF_DEBOUNCE_SECONDS,
        CONF_DELAY_OFF_SECONDS,
        CONF_DELAY_ON_SECONDS,
        CONF_DELAY_SECONDS,
        CONF_FLAG_ENTITY,
        CONF_FLAG_MATCH_STATE,
        CONF_FLAGS,
        CONF_FOLLOW_INVERT,
        CONF_MAX_ENFORCEMENTS_PER_MINUTE,
        CONF_OPERATOR,
        CONF_SAFETY_ACKNOWLEDGED,
        CONF_SOURCE_ENTITY,
        CONF_TARGET_VALUE,
        CONF_THRESHOLD,
        CONF_VERIFY_ENABLED,
        MODE_DYNAMIC_ATTRIBUTE,
        MODE_DYNAMIC_STATE,
        MODE_FIXED_ATTRIBUTE,
    )

    sentinel = {
        key: key.removeprefix(_PREFIX).removesuffix(".message") for key in EN_TEXTS
    }
    base = {CONF_RULE_NAME: "R", CONF_TARGET_ENTITIES: ["light.a"]}
    variants = [
        {**base, CONF_MODE: MODE_FIXED_STATE, CONF_TARGET_ENTITIES: ["a.x", "b.y"]},
        {
            **base,
            CONF_MODE: MODE_FIXED_STATE,
            CONF_DELAY_SECONDS: 5,
            CONF_FLAGS: [{CONF_FLAG_ENTITY: "a.b", CONF_FLAG_MATCH_STATE: "on"}],
            CONF_DEBOUNCE_ENABLED: True,
            CONF_DEBOUNCE_SECONDS: 3,
            CONF_MAX_ENFORCEMENTS_PER_MINUTE: 4,
            CONF_SAFETY_ACKNOWLEDGED: True,
            CONF_VERIFY_ENABLED: True,
        },
        {**base, CONF_MODE: MODE_DYNAMIC_STATE, CONF_SOURCE_ENTITY: "a.s"},
        {
            **base,
            CONF_MODE: MODE_DYNAMIC_STATE,
            CONF_SOURCE_ENTITY: "a.s",
            CONF_FOLLOW_INVERT: True,
            CONF_DELAY_ON_SECONDS: 2,
            CONF_DELAY_OFF_SECONDS: 3,
        },
        {
            **base,
            CONF_MODE: MODE_DYNAMIC_ATTRIBUTE,
            CONF_SOURCE_ENTITY: "a.s",
            CONF_ATTRIBUTE: "brightness",
        },
        {
            **base,
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "rgb_color",
            CONF_TARGET_VALUE: [1, 2, 3],
        },
        {
            **base,
            CONF_MODE: MODE_FIXED_ATTRIBUTE,
            CONF_ATTRIBUTE: "brightness",
            CONF_OPERATOR: "gt",
            CONF_THRESHOLD: 1,
            CONF_TARGET_VALUE: 1,
        },
    ]
    seen = set()
    for data in variants:
        seen.update(_build_summary(data, sentinel).split("\n\n"))

    class _Hass:
        class states:
            @staticmethod
            def get(entity_id):
                return None

    seen.add(_current_state_hint(_Hass, "a.b", sentinel))
    _Hass.states.get = staticmethod(lambda _e: type("S", (), {"state": "on"})())
    seen.add(_current_state_hint(_Hass, "a.b", sentinel))

    used = {line for line in seen if line in sentinel.values()}
    defined = {v for v in sentinel.values() if v.startswith(("summary_", "state_hint"))}
    assert used == defined
