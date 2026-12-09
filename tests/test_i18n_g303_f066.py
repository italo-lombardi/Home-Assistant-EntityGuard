"""G-303 (list_rules description) and F-066 (rule_name_ambiguous message).

G-303: the list_rules description must name exactly the keys the real service
returns per rule. F-066: an ambiguous rule name must point the user at the
rule's UUID (the Rule ID sensor's state), not the internal entry_id."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.translation import async_get_translations

from custom_components.entity_guard.const import DOMAIN, MODE_FIXED_STATE
from custom_components.entity_guard.services import async_register_services

from .test_i18n_cleanup import _rule_entry

PKG = Path(__file__).parent.parent / "custom_components" / "entity_guard"
FILES = {
    "strings.json": PKG / "strings.json",
    **{p.name: p for p in sorted((PKG / "translations").glob("*.json"))},
}
LIST_KEYS = "rule_id, name, target_entities, mode, status, enabled, suppressed_until"
EN_LIST = f"Return a status summary of every Entity Guard rule ({LIST_KEYS})."
EN_AMBIGUOUS = (
    "Multiple Entity Guard rules are named {rule_id}; use the rule's UUID "
    "instead (the state of its Rule ID sensor)."
)


def _load(name: str) -> dict:
    return json.loads(FILES[name].read_text(encoding="utf-8"))


def _list_desc(name: str) -> str:
    return _load(name)["services"]["list_rules"]["description"]


def _ambiguous(name: str) -> str:
    return _load(name)["exceptions"]["rule_name_ambiguous"]["message"]


@pytest.mark.parametrize("name", ["strings.json", "en.json"])
def test_english_text_exact(name: str) -> None:
    assert _list_desc(name) == EN_LIST
    assert _ambiguous(name) == EN_AMBIGUOUS


def test_services_yaml_list_rules_description() -> None:
    services = yaml.safe_load((PKG / "services.yaml").read_text(encoding="utf-8"))
    assert services["list_rules"]["description"] == EN_LIST


@pytest.mark.parametrize("name", sorted(FILES))
def test_list_rules_description_names_every_key(name: str) -> None:
    """Field names are keys, so every locale keeps them verbatim."""
    assert LIST_KEYS in _list_desc(name)


@pytest.mark.parametrize("name", sorted(FILES))
def test_ambiguous_message_points_to_rule_id_sensor(name: str) -> None:
    """Names the UUID and the file's own Rule ID sensor name; no entry_id."""
    text = _ambiguous(name)
    sensor = _load(name)["entity"]["sensor"]["rule_id"]["name"]
    assert "entry_id" not in text
    assert "UUID" in text
    assert sensor in text
    assert text.count("{rule_id}") == 1
    assert "{" not in text.replace("{rule_id}", "")


async def test_list_rules_description_matches_service_response(
    hass: HomeAssistant,
) -> None:
    """Derive the key list from the real service, not a copy of it."""
    _rule_entry(
        hass,
        "Listed",
        target_entities=["light.x"],
        mode=MODE_FIXED_STATE,
        trigger_states=["off"],
        target_state="on",
    )
    await async_register_services(hass)
    result = await hass.services.async_call(
        DOMAIN, "list_rules", {}, blocking=True, return_response=True
    )
    assert ", ".join(result["rules"][0]) == LIST_KEYS


async def test_suppress_ambiguous_name_points_to_uuid(hass: HomeAssistant) -> None:
    """Real service path: two rules share a name, suppress by that name."""
    for _ in range(2):
        _rule_entry(
            hass,
            "Dupe",
            target_entities=["light.x"],
            mode=MODE_FIXED_STATE,
            trigger_states=["off"],
            target_state="on",
        )
    await async_register_services(hass)
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "suppress",
            {"rule_id": "Dupe", "duration_minutes": 5},
            blocking=True,
        )
    err = exc.value
    assert err.translation_domain == DOMAIN
    assert err.translation_key == "rule_name_ambiguous"
    assert err.translation_placeholders == {"rule_id": "Dupe"}
    fallback = err.args[0]
    assert "UUID" in fallback
    assert "Rule ID sensor" in fallback
    assert "entry_id" not in fallback
    rendered = (await async_get_translations(hass, "en", "exceptions", {DOMAIN}))[
        f"component.{DOMAIN}.exceptions.rule_name_ambiguous.message"
    ]
    assert rendered.format(rule_id="Dupe") == EN_AMBIGUOUS.format(rule_id="Dupe")
