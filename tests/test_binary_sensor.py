"""Tests for Entity Guard binary sensor platform."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_guard.binary_sensor import (
    EntityGuardActiveSensor,
    EntityGuardArmedSensor,
    EntityGuardInCooldownSensor,
)
from custom_components.entity_guard.const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_RULE,
)


def _make_engine(
    armed=False,
    active=False,
    in_cooldown=False,
    verify_enabled=False,
    recently_enforced_verified=False,
    recently_enforced_unreachable=False,
    recently_enforced_cancelled=False,
):
    engine = MagicMock()
    engine.config.unique_id = "test-uid"
    engine.config.verify_enabled = verify_enabled
    engine.is_armed.return_value = armed
    engine.is_active.return_value = active
    engine.is_in_cooldown.return_value = in_cooldown
    engine.is_recently_enforced_verified.return_value = recently_enforced_verified
    engine.is_recently_enforced_unreachable.return_value = recently_enforced_unreachable
    engine.is_recently_enforced_cancelled.return_value = recently_enforced_cancelled
    return engine


def _make_rule_entry():
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE},
        title="Rule",
    )


# ---------------------------------------------------------------------------
# EntityGuardArmedSensor
# ---------------------------------------------------------------------------


def test_armed_sensor_is_on():
    entry = _make_rule_entry()
    engine = _make_engine(armed=True)
    sensor = EntityGuardArmedSensor(entry, engine)
    assert sensor.is_on is True


def test_armed_sensor_is_off():
    entry = _make_rule_entry()
    engine = _make_engine(armed=False)
    sensor = EntityGuardArmedSensor(entry, engine)
    assert sensor.is_on is False


# ---------------------------------------------------------------------------
# EntityGuardActiveSensor
# ---------------------------------------------------------------------------


def test_active_sensor_is_on():
    entry = _make_rule_entry()
    engine = _make_engine(active=True)
    sensor = EntityGuardActiveSensor(entry, engine)
    assert sensor.is_on is True


def test_active_sensor_is_off():
    entry = _make_rule_entry()
    engine = _make_engine(active=False)
    sensor = EntityGuardActiveSensor(entry, engine)
    assert sensor.is_on is False


# ---------------------------------------------------------------------------
# EntityGuardInCooldownSensor
# ---------------------------------------------------------------------------


def test_in_cooldown_sensor_is_on():
    entry = _make_rule_entry()
    engine = _make_engine(in_cooldown=True)
    sensor = EntityGuardInCooldownSensor(entry, engine)
    assert sensor.is_on is True


def test_in_cooldown_sensor_is_off():
    entry = _make_rule_entry()
    engine = _make_engine(in_cooldown=False)
    sensor = EntityGuardInCooldownSensor(entry, engine)
    assert sensor.is_on is False


# ---------------------------------------------------------------------------
# async_setup_entry
# ---------------------------------------------------------------------------


async def test_setup_entry_skips_hub(hass: HomeAssistant):
    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB}, title="Hub"
    )
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert added == []


async def test_setup_entry_adds_binary_sensors(hass: HomeAssistant):
    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    engine = _make_engine()
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert len(added) == 5
    types = [type(s).__name__ for s in added]
    assert "EntityGuardArmedSensor" in types
    assert "EntityGuardActiveSensor" in types
    assert "EntityGuardInCooldownSensor" in types
    assert "EntityGuardPendingSensor" in types
    assert "EntityGuardRecentlyEnforcedSensor" in types


# ---------------------------------------------------------------------------
# async_added_to_hass — dispatcher subscription
# ---------------------------------------------------------------------------


async def test_binary_sensor_async_added_subscribes(hass: HomeAssistant):
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    entry = _make_rule_entry()
    engine = _make_engine(armed=False)
    sensor = EntityGuardArmedSensor(entry, engine)
    sensor.hass = hass
    sensor.async_write_ha_state = MagicMock()

    await sensor.async_added_to_hass()

    async_dispatcher_send(hass, f"entity_guard_rule_update_{engine.config.unique_id}")
    await hass.async_block_till_done()
    sensor.async_write_ha_state.assert_called()


def test_pending_sensor_is_on():
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import EntityGuardPendingSensor
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.is_pending.return_value = True
    sensor = EntityGuardPendingSensor(entry, engine)
    assert sensor.is_on is True


def test_pending_sensor_is_off():
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import EntityGuardPendingSensor
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.is_pending.return_value = False
    sensor = EntityGuardPendingSensor(entry, engine)
    assert sensor.is_on is False


def test_recently_enforced_sensor_is_on():
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.name = "My Rule"
    engine.is_recently_enforced.return_value = True
    sensor = EntityGuardRecentlyEnforcedSensor(entry, engine)
    assert sensor.is_on is True


def test_recently_enforced_sensor_is_off():
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.name = "My Rule"
    engine.is_recently_enforced.return_value = False
    sensor = EntityGuardRecentlyEnforcedSensor(entry, engine)
    assert sensor.is_on is False


def test_recently_enforced_sensor_extra_state_attributes():
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
        MODE_FIXED_STATE,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="Balcony Rule"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.mode = MODE_FIXED_STATE
    engine.config.target_entities = ["light.balcony"]
    engine.config.target_state = "off"
    engine.config.target_value = None
    engine.config.delay_seconds = 10
    engine.is_recently_enforced.return_value = True
    sensor = EntityGuardRecentlyEnforcedSensor(entry, engine)
    # hass=None → target_entity_names falls back to entity IDs
    sensor.hass = None
    attrs = sensor.extra_state_attributes
    assert attrs["rule_name"] == "Balcony Rule"
    assert attrs["target_entities"] == ["light.balcony"]
    assert attrs["target_entity_names"] == ["light.balcony"]
    assert attrs["target"] == "off"
    assert attrs["delay_seconds"] == 10


async def test_recently_enforced_sensor_target_entity_names_with_hass(
    hass: HomeAssistant,
):
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
        MODE_FIXED_STATE,
    )

    # Entity with friendly_name in state attributes
    hass.states.async_set("light.balcony", "on", {"friendly_name": "Balcony Light"})
    # Entity with no friendly_name — falls back to entity_id
    hass.states.async_set("light.kitchen", "off", {})

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.mode = MODE_FIXED_STATE
    engine.config.target_entities = ["light.balcony", "light.kitchen", "light.missing"]
    engine.config.target_state = "off"
    engine.config.target_value = None
    engine.config.delay_seconds = 0
    engine.is_recently_enforced.return_value = True
    sensor = EntityGuardRecentlyEnforcedSensor(entry, engine)
    sensor.hass = hass
    attrs = sensor.extra_state_attributes
    assert attrs["target_entity_names"][0] == "Balcony Light"
    assert (
        attrs["target_entity_names"][1] == "light.kitchen"
    )  # no friendly_name → entity_id
    # missing entity → entity_id
    assert attrs["target_entity_names"][2] == "light.missing"


async def test_recently_enforced_subscribes_to_target_entity_changes(
    hass: HomeAssistant,
):
    """Re-writes state when a target entity registry entry changes (for friendly name refresh)."""
    from unittest.mock import MagicMock

    from homeassistant.helpers.entity_registry import async_get as async_get_er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
        MODE_FIXED_STATE,
    )

    er = async_get_er(hass)
    er.async_get_or_create("light", "test", "balcony", suggested_object_id="balcony")

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.mode = MODE_FIXED_STATE
    engine.config.target_entities = ["light.balcony"]
    engine.config.target_state = "off"
    engine.config.target_value = None
    engine.config.delay_seconds = 0
    engine.is_recently_enforced.return_value = False

    sensor = EntityGuardRecentlyEnforcedSensor(entry, engine)
    sensor.hass = hass
    sensor.async_write_ha_state = MagicMock()

    await sensor.async_added_to_hass()

    # Simulate entity registry update (e.g. rename) — sensor should re-write
    er.async_update_entity("light.balcony", name="Balcony Light")
    await hass.async_block_till_done()
    sensor.async_write_ha_state.assert_called()


async def test_recently_enforced_no_target_entities_no_subscription(
    hass: HomeAssistant,
):
    """No state change subscription when target_entities is empty."""
    from unittest.mock import MagicMock

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import (
        CONF_ENTRY_TYPE,
        DOMAIN,
        ENTRY_TYPE_RULE,
        MODE_FIXED_STATE,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="R"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.mode = MODE_FIXED_STATE
    engine.config.target_entities = []
    engine.config.target_state = "off"
    engine.config.target_value = None
    engine.config.delay_seconds = 0
    engine.is_recently_enforced.return_value = False

    sensor = EntityGuardRecentlyEnforcedSensor(entry, engine)
    sensor.hass = hass
    sensor.async_write_ha_state = MagicMock()
    await sensor.async_added_to_hass()  # must not raise
    sensor.async_write_ha_state.assert_called()


# ---------------------------------------------------------------------------
# EntityGuardRecentlyEnforcedVerifiedSensor + verify-on lifecycle
# ---------------------------------------------------------------------------


def test_recently_enforced_verified_sensor_is_on():
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedVerifiedSensor,
    )

    entry = _make_rule_entry()
    engine = _make_engine(recently_enforced_verified=True)
    sensor = EntityGuardRecentlyEnforcedVerifiedSensor(entry, engine)
    assert sensor.is_on is True


def test_recently_enforced_verified_sensor_is_off():
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedVerifiedSensor,
    )

    entry = _make_rule_entry()
    engine = _make_engine(recently_enforced_verified=False)
    sensor = EntityGuardRecentlyEnforcedVerifiedSensor(entry, engine)
    assert sensor.is_on is False


async def test_setup_entry_adds_verified_sensor_when_verify_on(hass: HomeAssistant):
    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    engine = _make_engine(verify_enabled=True)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert len(added) == 8
    type_names = [type(s).__name__ for s in added]
    assert "EntityGuardRecentlyEnforcedVerifiedSensor" in type_names
    assert "EntityGuardRecentlyEnforcedUnreachableSensor" in type_names
    assert "EntityGuardRecentlyEnforcedCancelledSensor" in type_names


async def test_setup_entry_omits_verified_sensor_when_verify_off(hass: HomeAssistant):
    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    engine = _make_engine(verify_enabled=False)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert "EntityGuardRecentlyEnforcedVerifiedSensor" not in [
        type(s).__name__ for s in added
    ]


async def test_setup_entry_disables_verified_row_on_verify_off(hass: HomeAssistant):
    """Verify ON->OFF: an existing registry row is disabled (not removed), reversibly."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.entity_registry import async_get as async_get_er

    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    entry.add_to_hass(hass)
    reg = async_get_er(hass)
    verified_uid = f"{entry.entry_id}_recently_enforced_verified"
    reg.async_get_or_create("binary_sensor", DOMAIN, verified_uid, config_entry=entry)

    engine = _make_engine(verify_enabled=False)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)

    eid = reg.async_get_entity_id("binary_sensor", DOMAIN, verified_uid)
    assert reg.async_get(eid).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert "EntityGuardRecentlyEnforcedVerifiedSensor" not in [
        type(s).__name__ for s in added
    ]


async def test_setup_entry_reenables_verified_row_on_verify_on(hass: HomeAssistant):
    """Verify OFF->ON: a row disabled by a prior verify-off is re-enabled, then added live."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.entity_registry import async_get as async_get_er

    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    entry.add_to_hass(hass)
    reg = async_get_er(hass)
    verified_uid = f"{entry.entry_id}_recently_enforced_verified"
    reg.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        verified_uid,
        config_entry=entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    engine = _make_engine(verify_enabled=True)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)

    eid = reg.async_get_entity_id("binary_sensor", DOMAIN, verified_uid)
    assert reg.async_get(eid).disabled_by is None
    assert "EntityGuardRecentlyEnforcedVerifiedSensor" in [
        type(s).__name__ for s in added
    ]


# ---------------------------------------------------------------------------
# EntityGuardRecentlyEnforcedUnreachableSensor + verify-on lifecycle
# ---------------------------------------------------------------------------


def test_recently_enforced_unreachable_sensor_is_on():
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedUnreachableSensor,
    )

    entry = _make_rule_entry()
    engine = _make_engine(recently_enforced_unreachable=True)
    sensor = EntityGuardRecentlyEnforcedUnreachableSensor(entry, engine)
    assert sensor.is_on is True


def test_recently_enforced_unreachable_sensor_is_off():
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedUnreachableSensor,
    )

    entry = _make_rule_entry()
    engine = _make_engine(recently_enforced_unreachable=False)
    sensor = EntityGuardRecentlyEnforcedUnreachableSensor(entry, engine)
    assert sensor.is_on is False


# ---------------------------------------------------------------------------
# EntityGuardRecentlyEnforcedCancelledSensor
# ---------------------------------------------------------------------------


def test_recently_enforced_cancelled_sensor_is_on():
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedCancelledSensor,
    )

    entry = _make_rule_entry()
    engine = _make_engine(recently_enforced_cancelled=True)
    sensor = EntityGuardRecentlyEnforcedCancelledSensor(entry, engine)
    assert sensor.is_on is True


def test_recently_enforced_cancelled_sensor_is_off():
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedCancelledSensor,
    )

    entry = _make_rule_entry()
    engine = _make_engine(recently_enforced_cancelled=False)
    sensor = EntityGuardRecentlyEnforcedCancelledSensor(entry, engine)
    assert sensor.is_on is False


@pytest.mark.parametrize(
    "cls_name",
    [
        "EntityGuardRecentlyEnforcedSensor",
        "EntityGuardRecentlyEnforcedVerifiedSensor",
        "EntityGuardRecentlyEnforcedUnreachableSensor",
        "EntityGuardRecentlyEnforcedCancelledSensor",
    ],
)
def test_all_recently_enforced_sensors_expose_rule_context(cls_name):
    """All three pulse sensors carry rule_name/target/delay attrs (not just the base one).

    Regression: verified/unreachable used to subclass EntityGuardBinarySensor
    directly, so automations triggered on them got None for target_entities and
    crashed on `None | join`.
    """
    import custom_components.entity_guard.binary_sensor as bs
    from custom_components.entity_guard.const import MODE_FIXED_STATE

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_RULE}, title="My Rule"
    )
    engine = MagicMock()
    engine.config.unique_id = "uid"
    engine.config.mode = MODE_FIXED_STATE
    engine.config.target_entities = ["light.balcony", "light.kitchen"]
    engine.config.target_state = "off"
    engine.config.target_value = None
    engine.config.delay_seconds = 90

    sensor = getattr(bs, cls_name)(entry, engine)
    attrs = sensor.extra_state_attributes

    assert attrs["rule_name"] == "My Rule"
    assert attrs["target_entities"] == ["light.balcony", "light.kitchen"]
    assert attrs["target"] == "off"
    assert attrs["delay_seconds"] == 90


async def test_setup_entry_adds_unreachable_sensor_when_verify_on(
    hass: HomeAssistant,
):
    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    engine = _make_engine(verify_enabled=True)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert "EntityGuardRecentlyEnforcedUnreachableSensor" in [
        type(s).__name__ for s in added
    ]


async def test_setup_entry_omits_unreachable_sensor_when_verify_off(
    hass: HomeAssistant,
):
    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    engine = _make_engine(verify_enabled=False)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert "EntityGuardRecentlyEnforcedUnreachableSensor" not in [
        type(s).__name__ for s in added
    ]


async def test_setup_entry_disables_unreachable_row_on_verify_off(
    hass: HomeAssistant,
):
    """Verify ON->OFF: an existing unreachable row is disabled (not removed)."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.entity_registry import async_get as async_get_er

    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    entry.add_to_hass(hass)
    reg = async_get_er(hass)
    unreachable_uid = f"{entry.entry_id}_recently_enforced_unreachable"
    reg.async_get_or_create(
        "binary_sensor", DOMAIN, unreachable_uid, config_entry=entry
    )

    engine = _make_engine(verify_enabled=False)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)

    eid = reg.async_get_entity_id("binary_sensor", DOMAIN, unreachable_uid)
    assert reg.async_get(eid).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert "EntityGuardRecentlyEnforcedUnreachableSensor" not in [
        type(s).__name__ for s in added
    ]


async def test_setup_entry_reenables_unreachable_row_on_verify_on(
    hass: HomeAssistant,
):
    """Verify OFF->ON: a disabled unreachable row is re-enabled, then added live."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.entity_registry import async_get as async_get_er

    from custom_components.entity_guard.binary_sensor import async_setup_entry

    entry = _make_rule_entry()
    entry.add_to_hass(hass)
    reg = async_get_er(hass)
    unreachable_uid = f"{entry.entry_id}_recently_enforced_unreachable"
    reg.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        unreachable_uid,
        config_entry=entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    engine = _make_engine(verify_enabled=True)
    hass.data.setdefault(DOMAIN, {})["engines"] = {entry.entry_id: engine}
    added = []
    await async_setup_entry(hass, entry, added.extend)

    eid = reg.async_get_entity_id("binary_sensor", DOMAIN, unreachable_uid)
    assert reg.async_get(eid).disabled_by is None
    assert "EntityGuardRecentlyEnforcedUnreachableSensor" in [
        type(s).__name__ for s in added
    ]


# ---------------------------------------------------------------------------
# G-305: follow rules publish the LIVE desired value + per-direction delay
# ---------------------------------------------------------------------------


def _real_follow_engine(hass, **overrides):
    from custom_components.entity_guard.const import (
        MODE_DYNAMIC_STATE,
        SOURCE_VALUE_FROM_STATE,
    )
    from custom_components.entity_guard.models import RuleConfig
    from custom_components.entity_guard.rule_engine import RuleEngine
    from custom_components.entity_guard.storage import EntityGuardStore

    base = {
        "name": "Follow",
        "unique_id": "uid-follow",
        "target_entities": ["light.hall"],
        "mode": MODE_DYNAMIC_STATE,
        "trigger_states": [],
        "target_state": "off",
        "delay_seconds": 5,
        "attribute": None,
        "operator": None,
        "threshold": None,
        "target_value": None,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
        "source_entity": "input_boolean.src",
        "follow_invert": False,
        "source_value_from": SOURCE_VALUE_FROM_STATE,
        "source_attribute": None,
    }
    base.update(overrides)
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    return RuleEngine(hass, RuleConfig(**base), store, lambda: True)


@pytest.mark.parametrize(
    "cls_name",
    [
        "EntityGuardRecentlyEnforcedSensor",
        "EntityGuardRecentlyEnforcedVerifiedSensor",
        "EntityGuardRecentlyEnforcedUnreachableSensor",
        "EntityGuardRecentlyEnforcedCancelledSensor",
    ],
)
async def test_recently_enforced_follow_state_live_target_and_delay(
    hass: HomeAssistant, cls_name
):
    """dynamic_state: target = live 'on'/'off' from the source, delay_seconds =
    the per-direction delay actually applied. Pre-fix target was None and
    delay_seconds the unused shared 5."""
    import custom_components.entity_guard.binary_sensor as bs

    engine = _real_follow_engine(hass, delay_on_seconds=2, delay_off_seconds=9)
    sensor = getattr(bs, cls_name)(_make_rule_entry(), engine)
    sensor.hass = hass
    hass.states.async_set("light.hall", "off")

    hass.states.async_set("input_boolean.src", "on")
    attrs = sensor.extra_state_attributes
    assert (attrs["target"], attrs["delay_seconds"]) == ("on", 2)

    hass.states.async_set("input_boolean.src", "off")
    attrs = sensor.extra_state_attributes
    assert (attrs["target"], attrs["delay_seconds"]) == ("off", 9)

    # Source offline: no desired direction → None + the shared fallback delay.
    hass.states.async_set("input_boolean.src", "unavailable")
    attrs = sensor.extra_state_attributes
    assert (attrs["target"], attrs["delay_seconds"]) == (None, 5)


async def test_recently_enforced_follow_attribute_live_target(hass: HomeAssistant):
    """dynamic_attribute: target = the live (coerced) source value; delay is the
    shared delay_seconds (per-direction overrides are dynamic_state-only)."""
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import MODE_DYNAMIC_ATTRIBUTE

    engine = _real_follow_engine(
        hass,
        mode=MODE_DYNAMIC_ATTRIBUTE,
        attribute="brightness",
        source_entity="input_number.level",
        delay_on_seconds=2,
        delay_off_seconds=9,
    )
    sensor = EntityGuardRecentlyEnforcedSensor(_make_rule_entry(), engine)
    sensor.hass = hass
    hass.states.async_set("input_number.level", "128.0")
    attrs = sensor.extra_state_attributes
    assert (attrs["target"], attrs["delay_seconds"]) == (128, 5)


async def test_recently_enforced_fixed_attribute_target_unchanged(hass: HomeAssistant):
    """Guard: fixed_attribute keeps publishing the configured target_value."""
    from custom_components.entity_guard.binary_sensor import (
        EntityGuardRecentlyEnforcedSensor,
    )
    from custom_components.entity_guard.const import MODE_FIXED_ATTRIBUTE

    engine = _real_follow_engine(
        hass,
        mode=MODE_FIXED_ATTRIBUTE,
        attribute="brightness",
        operator="gt",
        threshold=200,
        target_value=150,
        source_entity=None,
    )
    sensor = EntityGuardRecentlyEnforcedSensor(_make_rule_entry(), engine)
    sensor.hass = hass
    attrs = sensor.extra_state_attributes
    assert (attrs["target"], attrs["delay_seconds"]) == (150, 5)


async def test_recently_enforced_follow_pulse_end_to_end(hass: HomeAssistant):
    """G-305 end-to-end: a real follow rule entry is set up through HA, a real
    source flip fires a real enforce, and the PULSE sensor's written state carries
    the live desired value + the on-direction delay. Pre-fix the written state had
    target=None and delay_seconds = the unused shared delay."""
    from datetime import timedelta
    from unittest.mock import AsyncMock, patch

    from homeassistant.helpers import entity_registry as er
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import (
        async_fire_time_changed,
        async_mock_service,
    )

    from custom_components.entity_guard.const import STARTUP_GRACE_PERIOD_SECONDS

    hass.states.async_set("input_boolean.src", "off")
    hass.states.async_set("switch.pump", "off")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
            "rule_id": "g305-uuid",
            "rule_name": "Pump Follow",
            "target_entities": ["switch.pump"],
            "mode": "dynamic_state",
            "source_entity": "input_boolean.src",
            "delay_seconds": 5,
            "delay_on_seconds": 0,
            "delay_off_seconds": 9,
            "flags": [],
            "debounce_enabled": False,
            "max_enforcements_per_minute": 10,
        },
        title="Pump Follow",
        unique_id="g305-uuid",
    )
    entry.add_to_hass(hass)
    # Only the Lovelace card install (needs hass.http) is stubbed; the entry,
    # hub, engine and binary_sensor platform all set up for real.
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    # After setup: loading the switch platform registers the real switch services.
    turn_on = async_mock_service(hass, "switch", "turn_on")
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=STARTUP_GRACE_PERIOD_SECONDS + 1)
    )
    await hass.async_block_till_done()
    eid = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_recently_enforced"
    )
    assert hass.states.get(eid).state == "off"

    hass.states.async_set("input_boolean.src", "on")  # real flip → real enforce
    await hass.async_block_till_done()

    assert [c.data["entity_id"] for c in turn_on] == ["switch.pump"]
    pulse = hass.states.get(eid)
    assert pulse.state == "on"
    assert (pulse.attributes["target"], pulse.attributes["delay_seconds"]) == ("on", 0)
    assert await hass.config_entries.async_unload(entry.entry_id)
