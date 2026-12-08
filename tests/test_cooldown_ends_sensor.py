"""F-046: `sensor.<rule>_cooldown_ends` TIMESTAMP sensor, driven through the real integration.

The scalar `cooldown_remaining` is written once at cooldown start and at expiry, so a
template like `< 20` never fires mid-cooldown. The timestamp sensor lets HA render a
live countdown with no per-second writes. These tests set the whole integration up
(hub + rule entry, real store, real entity platform) and enforce through the real
`async_evaluate` path, then read the entity STATE HA publishes. Nothing is mocked
except the service the engine calls and the card installer.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.entity_guard.const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_RULE,
    STATUS_ARMED,
    STATUS_COOLDOWN,
)
from custom_components.entity_guard.rule_engine import RuleEngine

DEBOUNCE = 60


async def _setup(hass: HomeAssistant) -> tuple[MockConfigEntry, RuleEngine]:
    hub = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB}, title="Hub"
    )
    rule = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="Test Rule",
        unique_id="test-rule-uuid",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
            "rule_id": "test-rule-uuid",
            "rule_name": "Test Rule",
            "target_entities": ["light.bedroom"],
            "mode": "fixed_state",
            "trigger_states": ["on"],
            "target_state": "off",
            "delay_seconds": 0,
            "flags": [],
            "debounce_enabled": True,
            "debounce_seconds": DEBOUNCE,
            "max_enforcements_per_minute": 10,
            "safety_acknowledged": False,
        },
    )
    hub.add_to_hass(hass)
    rule.add_to_hass(hass)

    async def _turn_off(call):  # the device obeys, like a real light
        hass.states.async_set("light.bedroom", "off")

    hass.services.async_register("light", "turn_off", _turn_off)
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        assert await hass.config_entries.async_setup(hub.entry_id)
        await hass.async_block_till_done()
    engine = hass.data[DOMAIN]["engines"][rule.entry_id]
    engine._startup_complete = True  # skip the startup grace window
    return rule, engine


def _entity_id(hass: HomeAssistant, rule: MockConfigEntry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{rule.entry_id}_cooldown_ends"
    )
    assert entity_id is not None, "cooldown_ends sensor not created"
    return entity_id


def _ends(hass: HomeAssistant, rule: MockConfigEntry):
    state = hass.states.get(_entity_id(hass, rule))
    assert state is not None
    return None if state.state == STATE_UNKNOWN else dt_util.parse_datetime(state.state)


async def _enforce(hass: HomeAssistant, engine: RuleEngine) -> None:
    hass.states.async_set("light.bedroom", "on")
    await engine.async_evaluate("light.bedroom", hass.states.get("light.bedroom"))
    await hass.async_block_till_done()


async def test_unknown_without_cooldown_and_is_timestamp(hass: HomeAssistant):
    rule, _engine = await _setup(hass)
    state = hass.states.get(_entity_id(hass, rule))
    assert state.state == STATE_UNKNOWN
    assert state.attributes["device_class"] == SensorDeviceClass.TIMESTAMP


async def test_cooldown_start_sets_ends_to_start_plus_debounce(hass: HomeAssistant):
    rule, engine = await _setup(hass)
    before = dt_util.utcnow()
    await _enforce(hass, engine)
    after = dt_util.utcnow()

    assert engine.current_status() == STATUS_COOLDOWN
    ends = _ends(hass, rule)
    assert ends is not None
    assert (
        before + timedelta(seconds=DEBOUNCE) <= engine.state.cooldowns["light.bedroom"]
    )
    assert engine.state.cooldowns["light.bedroom"] <= after + timedelta(
        seconds=DEBOUNCE
    )
    # The published state is the engine's own absolute end (HA renders timestamps
    # at whole-second precision).
    assert ends == engine.state.cooldowns["light.bedroom"].replace(microsecond=0)


async def test_cooldown_expiry_clears_ends(hass: HomeAssistant, freezer):
    rule, engine = await _setup(hass)
    await _enforce(hass, engine)
    assert _ends(hass, rule) is not None

    freezer.tick(timedelta(seconds=DEBOUNCE + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert engine.current_status() == STATUS_ARMED
    assert _ends(hass, rule) is None


@pytest.mark.parametrize("reset", ["async_reset_cooldowns", "async_clear_history"])
async def test_reset_clears_ends(hass: HomeAssistant, reset: str):
    rule, engine = await _setup(hass)
    await _enforce(hass, engine)
    assert _ends(hass, rule) is not None

    await getattr(engine, reset)()
    await hass.async_block_till_done()

    assert _ends(hass, rule) is None


async def test_restart_mid_cooldown_restores_ends(hass: HomeAssistant):
    rule, engine = await _setup(hass)
    await _enforce(hass, engine)
    end = engine.state.cooldowns["light.bedroom"]

    # Real restart of the rule: unload (engine saved) -> fresh engine + fresh entity.
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        assert await hass.config_entries.async_reload(rule.entry_id)
        await hass.async_block_till_done()

    reloaded = hass.data[DOMAIN]["engines"][rule.entry_id]
    assert reloaded is not engine
    assert _ends(hass, rule) == end.replace(microsecond=0)


async def test_multi_target_reports_latest_end(hass: HomeAssistant):
    """Matches cooldown_remaining (max) so the two sensors never disagree."""
    rule, engine = await _setup(hass)
    now = dt_util.now()
    engine.state.cooldowns["light.bedroom"] = now + timedelta(seconds=30)
    engine.state.cooldowns["light.kitchen"] = now + timedelta(seconds=90)
    engine.state.cooldowns["light.old"] = now - timedelta(seconds=5)  # already over
    engine._broadcast_status()
    await hass.async_block_till_done()

    assert _ends(hass, rule) == (now + timedelta(seconds=90)).replace(microsecond=0)


async def test_already_elapsed_end_is_not_reported(hass: HomeAssistant):
    """An end in the past (expiry repaint not yet run) must read unknown, not a
    stale timestamp — same past-skipping as cooldown_remaining."""
    rule, engine = await _setup(hass)
    engine.state.cooldowns["light.bedroom"] = dt_util.now() - timedelta(seconds=5)
    engine._broadcast_status()
    await hass.async_block_till_done()

    assert _ends(hass, rule) is None
