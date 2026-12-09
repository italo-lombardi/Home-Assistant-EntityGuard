"""Engine-published per-target compliance (status sensor `target_compliance`).

Drives a REAL rule config entry (real RuleEngine + real sensor platform) with
hass.states.async_set and reads the real status-sensor state attributes. The
card renders ✓/⚠/unknown straight from this map, so it must agree with the
engine's own trigger decision (tolerances, operator/threshold, follow on-states).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard.const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_RULE,
    signal_rule_update,
)


async def _setup_rule(hass: HomeAssistant, **data) -> tuple[MockConfigEntry, str]:
    """Set up a real rule entry; return (entry, status sensor entity_id)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
            "rule_id": "compliance-uid",
            "rule_name": "Compliance Rule",
            "delay_seconds": 0,
            "flags": [],
            "debounce_enabled": False,
            "max_enforcements_per_minute": 10,
            **data,
        },
        title="Compliance Rule",
        unique_id="compliance-uid",
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.entity_guard._async_install_card",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.entity_guard._async_ensure_hub",
            new_callable=AsyncMock,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    status_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_status"
    )
    assert status_id is not None
    return entry, status_id


def _compliance(hass: HomeAssistant, status_id: str) -> dict:
    return hass.states.get(status_id).attributes["target_compliance"]


async def _set(hass: HomeAssistant, entity_id: str, state: str, **attrs) -> None:
    hass.states.async_set(entity_id, state, attrs)
    await hass.async_block_till_done()


@pytest.fixture
async def unload(hass: HomeAssistant):
    """Unload every entry at teardown so no engine timer lingers."""
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_rgb_red_vs_yellow_is_non_compliant_and_tolerance_is_compliant(
    hass: HomeAssistant, unload
):
    """rgb [255,0,0] desired: yellow (same red channel) is NOT compliant; a
    within-±10-per-channel color IS compliant (engine tolerance)."""
    await _set(hass, "light.strip", "on", rgb_color=[255, 255, 0])
    _, status = await _setup_rule(
        hass,
        target_entities=["light.strip"],
        mode="fixed_attribute",
        attribute="rgb_color",
        target_value=[255, 0, 0],
    )
    assert _compliance(hass, status) == {"light.strip": False}

    await _set(hass, "light.strip", "on", rgb_color=[250, 5, 3])
    assert _compliance(hass, status) == {"light.strip": True}


async def test_kelvin_within_tolerance_is_compliant(hass: HomeAssistant, unload):
    """2725 K vs desired 2700 K is within the engine's ±50 K → compliant."""
    await _set(hass, "light.bulb", "on", color_temp_kelvin=2725)
    _, status = await _setup_rule(
        hass,
        target_entities=["light.bulb"],
        mode="fixed_attribute",
        attribute="color_temp_kelvin",
        target_value=2700,
    )
    assert _compliance(hass, status) == {"light.bulb": True}

    await _set(hass, "light.bulb", "on", color_temp_kelvin=4000)
    assert _compliance(hass, status) == {"light.bulb": False}


async def test_fixed_attribute_threshold_not_met_is_compliant(
    hass: HomeAssistant, unload
):
    """'brightness > 200 → 150': 100 doesn't trigger → compliant even though it
    differs from target_value; 250 triggers → non-compliant."""
    await _set(hass, "light.lamp", "on", brightness=100)
    _, status = await _setup_rule(
        hass,
        target_entities=["light.lamp"],
        mode="fixed_attribute",
        attribute="brightness",
        operator="gt",
        threshold=200,
        target_value=150,
    )
    assert _compliance(hass, status) == {"light.lamp": True}

    await _set(hass, "light.lamp", "on", brightness=250)
    assert _compliance(hass, status) == {"light.lamp": False}


async def test_offline_target_is_null(hass: HomeAssistant, unload):
    """unavailable / unknown / absent target → null (not judged), per target."""
    await _set(hass, "switch.a", "on")
    await _set(hass, "switch.b", "unavailable")
    _, status = await _setup_rule(
        hass,
        target_entities=["switch.a", "switch.b", "switch.missing"],
        mode="fixed_state",
        trigger_states=["on"],
        target_state="off",
    )
    assert _compliance(hass, status) == {
        "switch.a": False,
        "switch.b": None,
        "switch.missing": None,
    }

    await _set(hass, "switch.a", "unknown")
    await _set(hass, "switch.b", "off")
    assert _compliance(hass, status) == {
        "switch.a": None,
        "switch.b": True,
        "switch.missing": None,
    }


async def test_color_rule_on_off_light_is_null(hass: HomeAssistant, unload):
    """Engine skips color judging on an OFF light (light_off) → null, not ✓/⚠."""
    await _set(hass, "light.strip", "off")
    _, status = await _setup_rule(
        hass,
        target_entities=["light.strip"],
        mode="fixed_attribute",
        attribute="rgb_color",
        target_value=[255, 0, 0],
    )
    assert _compliance(hass, status) == {"light.strip": None}


async def test_numeric_attribute_missing_is_null(hass: HomeAssistant, unload):
    """'brightness gt 200' on an OFF light (no brightness attr) → null, not ✓:
    the engine can't judge a missing/non-numeric value."""
    await _set(hass, "light.lamp", "off")
    _, status = await _setup_rule(
        hass,
        target_entities=["light.lamp"],
        mode="fixed_attribute",
        attribute="brightness",
        operator="gt",
        threshold=200,
        target_value=150,
    )
    assert _compliance(hass, status) == {"light.lamp": None}


async def test_follow_multi_state_targets(hass: HomeAssistant, unload):
    """dynamic_state: climate 'heat' and vacuum 'cleaning' read ON via the
    engine's per-domain on-states; a docked vacuum while source on is ⚠; a
    source change re-publishes the map; source offline → null."""
    await _set(hass, "input_boolean.src", "on")
    await _set(hass, "climate.den", "heat")
    await _set(hass, "vacuum.robo", "docked")
    _, status = await _setup_rule(
        hass,
        target_entities=["climate.den", "vacuum.robo"],
        mode="dynamic_state",
        source_entity="input_boolean.src",
    )
    assert _compliance(hass, status) == {"climate.den": True, "vacuum.robo": False}

    await _set(hass, "vacuum.robo", "cleaning")
    assert _compliance(hass, status) == {"climate.den": True, "vacuum.robo": True}

    # Source flips off: no target event, map must still refresh from the source.
    await _set(hass, "input_boolean.src", "off")
    assert _compliance(hass, status) == {"climate.den": False, "vacuum.robo": False}

    await _set(hass, "input_boolean.src", "unavailable")
    assert _compliance(hass, status) == {"climate.den": None, "vacuum.robo": None}


async def test_dynamic_attribute_follows_source_value(hass: HomeAssistant, unload):
    """dynamic_attribute: target brightness vs live source value."""
    await _set(hass, "input_number.level", "128")
    await _set(hass, "light.lamp", "on", brightness=128)
    _, status = await _setup_rule(
        hass,
        target_entities=["light.lamp"],
        mode="dynamic_attribute",
        attribute="brightness",
        source_entity="input_number.level",
    )
    assert _compliance(hass, status) == {"light.lamp": True}

    await _set(hass, "input_number.level", "200")
    assert _compliance(hass, status) == {"light.lamp": False}


async def test_no_state_write_when_compliance_unchanged(hass: HomeAssistant, unload):
    """An unrelated target attribute change that keeps compliance identical
    must not write the status sensor (no recorder/attribute churn)."""
    await _set(hass, "light.lamp", "on", brightness=100, friendly_name="Lamp")
    _, status = await _setup_rule(
        hass,
        target_entities=["light.lamp"],
        mode="fixed_attribute",
        attribute="brightness",
        operator="gt",
        threshold=200,
        target_value=150,
    )
    writes = []

    @callback
    def _on_change(event):
        # @callback: a plain lambda would run as an executor job and race the assert.
        if event.data["entity_id"] == status:
            writes.append(event)

    hass.bus.async_listen("state_changed", _on_change)
    # Engine-side guard too: HA already drops an identical-attribute write, so
    # also count the per-rule refresh signal (fans out to ~10 entities).
    signals = []
    async_dispatcher_connect(
        hass, signal_rule_update("compliance-uid"), callback(lambda: signals.append(1))
    )
    before = hass.states.get(status).last_updated

    await _set(hass, "light.lamp", "on", brightness=120, friendly_name="Lamp 2")
    assert _compliance(hass, status) == {"light.lamp": True}
    assert hass.states.get(status).last_updated == before
    assert writes == []
    assert signals == []

    # A change that DOES flip compliance writes exactly once.
    await _set(hass, "light.lamp", "on", brightness=250, friendly_name="Lamp 2")
    assert _compliance(hass, status) == {"light.lamp": False}
    assert len(writes) == 1


async def test_fixed_state_jammed_lock_is_non_compliant(hass: HomeAssistant, unload):
    """NEW-2: a jammed lock is at desired in no direction → ⚠ (False), even
    though 'jammed' is not a trigger state; locked → ✓."""
    await _set(hass, "lock.door", "jammed")
    _, status = await _setup_rule(
        hass,
        target_entities=["lock.door"],
        mode="fixed_state",
        trigger_states=["unlocked"],
        target_state="locked",
    )
    assert _compliance(hass, status) == {"lock.door": False}

    await _set(hass, "lock.door", "locked")
    assert _compliance(hass, status) == {"lock.door": True}


async def test_follow_jammed_lock_and_errored_robots_non_compliant(
    hass: HomeAssistant, unload
):
    """NEW-2 (shared helper): with the source OFF a jammed lock / errored
    vacuum / errored lawn_mower is not-on, but NOT at desired → ⚠ (False)."""
    await _set(hass, "input_boolean.src", "off")
    await _set(hass, "lock.door", "jammed")
    await _set(hass, "vacuum.robo", "error")
    await _set(hass, "lawn_mower.mow", "error")
    _, status = await _setup_rule(
        hass,
        target_entities=["lock.door", "vacuum.robo", "lawn_mower.mow"],
        mode="dynamic_state",
        source_entity="input_boolean.src",
    )
    assert _compliance(hass, status) == {
        "lock.door": False,
        "vacuum.robo": False,
        "lawn_mower.mow": False,
    }

    await _set(hass, "lock.door", "locked")
    await _set(hass, "vacuum.robo", "docked")
    await _set(hass, "lawn_mower.mow", "docked")
    assert _compliance(hass, status) == {
        "lock.door": True,
        "vacuum.robo": True,
        "lawn_mower.mow": True,
    }


async def test_dynamic_brightness_off_light_is_null(hass: HomeAssistant, unload):
    """Q4 widened: dynamic_attribute brightness on an OFF light (attribute
    missing) or a non-numeric value → null (neutral), not a permanent ⚠."""
    await _set(hass, "input_number.level", "128")
    await _set(hass, "light.lamp", "off")
    _, status = await _setup_rule(
        hass,
        target_entities=["light.lamp"],
        mode="dynamic_attribute",
        attribute="brightness",
        source_entity="input_number.level",
    )
    assert _compliance(hass, status) == {"light.lamp": None}

    await _set(hass, "light.lamp", "on", brightness="bright")
    assert _compliance(hass, status) == {"light.lamp": None}

    await _set(hass, "light.lamp", "on", brightness=128)
    assert _compliance(hass, status) == {"light.lamp": True}


async def test_dynamic_rgb_off_light_is_null(hass: HomeAssistant, unload):
    """Q4 widened: dynamic_attribute rgb_color on an OFF light → null, the same
    verdict the fixed-mode colour rule gives (light_off)."""
    await _set(hass, "input_text.colour", "on", rgb_color=[255, 0, 0])
    await _set(hass, "light.strip", "off")
    _, status = await _setup_rule(
        hass,
        target_entities=["light.strip"],
        mode="dynamic_attribute",
        attribute="rgb_color",
        source_entity="input_text.colour",
        source_value_from="attribute",
        source_attribute="rgb_color",
    )
    assert _compliance(hass, status) == {"light.strip": None}

    # OFF light still carrying a stale colour attribute → null too.
    await _set(hass, "light.strip", "off", rgb_color=[255, 255, 0])
    assert _compliance(hass, status) == {"light.strip": None}

    await _set(hass, "light.strip", "on", rgb_color=[255, 255, 0])
    assert _compliance(hass, status) == {"light.strip": False}


async def test_dynamic_rgb_on_light_missing_attribute_is_null(
    hass: HomeAssistant, unload
):
    """Q4: an ON light that publishes no rgb_color (e.g. it is in colour-temp mode)
    can't be judged → null, not a false ⚠. Only the value-is-None guard covers
    this: a colour attribute skips the numeric check, and the trigger decision
    holds (not triggered) on a missing target value, which alone would read
    compliant."""
    await _set(hass, "input_text.colour", "on", rgb_color=[255, 0, 0])
    await _set(hass, "light.strip", "on")  # on, but no rgb_color attribute
    _, status = await _setup_rule(
        hass,
        target_entities=["light.strip"],
        mode="dynamic_attribute",
        attribute="rgb_color",
        source_entity="input_text.colour",
        source_value_from="attribute",
        source_attribute="rgb_color",
    )
    assert _compliance(hass, status) == {"light.strip": None}

    # Once it publishes the colour it is judged again.
    await _set(hass, "light.strip", "on", rgb_color=[0, 255, 0])
    assert _compliance(hass, status) == {"light.strip": False}
    await _set(hass, "light.strip", "on", rgb_color=[255, 0, 0])
    assert _compliance(hass, status) == {"light.strip": True}


async def test_source_is_target_skip_is_null(hass: HomeAssistant, unload):
    """A decision skip reason (dynamic source listed as its own target →
    source_is_target) is 'not judged' → null, never ✓."""
    await _set(hass, "light.lamp", "on", brightness=128)
    _, status = await _setup_rule(
        hass,
        target_entities=["light.lamp"],
        mode="dynamic_attribute",
        attribute="brightness",
        source_entity="light.lamp",
        source_value_from="attribute",
        source_attribute="brightness",
    )
    assert _compliance(hass, status) == {"light.lamp": None}


def _desired(hass: HomeAssistant, status_id: str):
    return hass.states.get(status_id).attributes["follow_desired_state"]


async def test_follow_desired_state_is_domain_native(hass: HomeAssistant, unload):
    """P-017: the ⚠ desired label for dynamic_state targets is the engine's
    domain-native word (FOLLOW_STATE_ALIASES), per target; on/off elsewhere;
    None when the source is offline."""
    await _set(hass, "input_boolean.src", "on")
    for eid, st in (
        ("lock.door", "locked"),
        ("cover.blind", "closed"),
        ("vacuum.robo", "docked"),
        ("switch.plug", "off"),
    ):
        await _set(hass, eid, st)
    _, status = await _setup_rule(
        hass,
        target_entities=["lock.door", "cover.blind", "vacuum.robo", "switch.plug"],
        mode="dynamic_state",
        source_entity="input_boolean.src",
    )
    assert _desired(hass, status) == {
        "lock.door": "unlocked",
        "cover.blind": "open",
        "vacuum.robo": "cleaning",
        "switch.plug": "on",
    }

    await _set(hass, "input_boolean.src", "off")
    assert _desired(hass, status) == {
        "lock.door": "locked",
        "cover.blind": "closed",
        "vacuum.robo": "docked",
        "switch.plug": "off",
    }

    await _set(hass, "input_boolean.src", "unavailable")
    assert _desired(hass, status) is None


async def test_follow_desired_state_absent_for_fixed_rules(hass: HomeAssistant, unload):
    """Non-follow rules publish None (the card labels them from target_state)."""
    await _set(hass, "switch.a", "on")
    _, status = await _setup_rule(
        hass,
        target_entities=["switch.a"],
        mode="fixed_state",
        trigger_states=["on"],
        target_state="off",
    )
    assert _desired(hass, status) is None
