"""Sensor platform for Entity Guard."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_RULE,
    STATUS_VALUES,
    entry_has_safety_target,
    signal_master,
    signal_rule_update,
)

if TYPE_CHECKING:  # pragma: no cover
    from .rule_engine import RuleEngine

_LOGGER = logging.getLogger(__name__)


def _device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return device info for a rule entry."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Entity Guard",
        model="Rule",
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Entity Guard sensors from a config entry."""
    if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_RULE:
        return

    engine: RuleEngine = hass.data[DOMAIN]["engines"][entry.entry_id]

    sensors: list[SensorEntity] = [
        EntityGuardStatusSensor(entry, engine),
        EntityGuardLastEnforcedSensor(entry, engine),
        EntityGuardEnforcementCountTodaySensor(entry, engine),
        EntityGuardEnforcementCountTotalSensor(entry, engine),
        EntityGuardSkipCountTodaySensor(entry, engine),
        EntityGuardSkipCountTotalSensor(entry, engine),
        EntityGuardCooldownRemainingSensor(entry, engine),
        EntityGuardCooldownEndsSensor(entry, engine),
        EntityGuardSuppressedUntilSensor(entry, engine),
        EntityGuardRuleIdSensor(entry, engine),
    ]

    # Safety-only sensor: same disable-on-reconcile lifecycle as binary_sensor's
    # verify-only twins — when the safety targets go away, disable the registry
    # row (orderly "disabled", not a dangling "unavailable"); re-enable when back.
    ent_reg = er.async_get(hass)
    existing = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_safety_status"
    )
    if entry_has_safety_target(entry):
        if existing is not None and ent_reg.async_get(existing).disabled_by is (
            er.RegistryEntryDisabler.INTEGRATION
        ):
            # ponytail: HA answers this disabled_by change with ONE extra entry
            # reload RELOAD_AFTER_UPDATE_DELAY (~30 s) later (only CONFIG_ENTRY
            # re-enables skip it), which restarts startup grace and drops any
            # armed verify as unloaded. Ceiling: one bounded reload per safety
            # target remove->re-add, locked by
            # test_safety_status_reenable_triggers_one_extra_delayed_reload.
            # Upgrade path: when the safety targets go, keep the sensor
            # registered but report it unavailable instead of registry-disabling
            # it, so re-adding is no registry change and costs no second reload.
            ent_reg.async_update_entity(existing, disabled_by=None)
        sensors.append(EntityGuardSafetyStatusSensor(entry, engine))
    elif existing is not None and ent_reg.async_get(existing).disabled_by is None:
        ent_reg.async_update_entity(
            existing, disabled_by=er.RegistryEntryDisabler.INTEGRATION
        )

    async_add_entities(sensors)


class EntityGuardSensor(SensorEntity):
    """Base class for Entity Guard sensors."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        entry: ConfigEntry,
        engine: RuleEngine,
        translation_key: str,
        suffix: str,
    ) -> None:
        """Initialize the sensor."""
        self._entry = entry
        self._engine = engine
        self._attr_translation_key = translation_key
        self._attr_unique_id = f"{entry.entry_id}_{suffix}"
        self._attr_device_info = _device_info(entry)

    async def async_added_to_hass(self) -> None:
        """Subscribe to dispatcher updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_rule_update(self._engine.config.unique_id),
                self._handle_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_master(), self._handle_update)
        )
        self.async_write_ha_state()

    @callback
    def _handle_update(self, *args: object) -> None:
        """Handle a dispatcher update."""
        self.async_write_ha_state()


class EntityGuardStatusSensor(EntityGuardSensor):
    """Sensor exposing current rule status."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = list(STATUS_VALUES)
    # target_outcomes + pending_enforcement_due + cooldown_ends change on every
    # enforce, target_compliance / follow_desired_state on every target/source
    # move; keep them out of the recorder to avoid bloating state history.
    _unrecorded_attributes = frozenset(
        {
            "target_outcomes",
            "pending_enforcement_due",
            "cooldown_ends",
            "target_compliance",
            "follow_desired_state",
        }
    )

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the status sensor."""
        super().__init__(entry, engine, "status", "status")

    @property
    def native_value(self) -> str:
        """Return current status string."""
        return self._engine.current_status()

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return suppression metadata, target entities, and flag conditions."""
        flags = []
        for flag in self._engine.config.flags or []:
            state_obj = self.hass.states.get(flag.entity) if self.hass else None
            current = state_obj.state if state_obj is not None else None
            flags.append(
                {
                    "entity": flag.entity,
                    "required": flag.match_state,
                    "current": current,
                    "matches": current == flag.match_state,
                }
            )
        return {
            "suppression_reason": self._engine.state.suppression_reason,
            "mode": self._engine.config.mode,
            "source_entity": self._engine.config.source_entity,
            "follow_invert": self._engine.config.follow_invert,
            "follow_desired_on": self._engine.follow_desired_on(),
            # {target: domain-native desired state} — the card's ⚠ label.
            "follow_desired_state": self._engine.follow_desired_state(),
            "attribute": self._engine.config.attribute,
            "attribute_desired_value": self._engine.attribute_desired_value(),
            "target_entities": list(self._engine.config.target_entities or []),
            "target_state": self._engine.config.target_state,
            "trigger_states": list(self._engine.config.trigger_states or []),
            "consecutive_errors": int(self._engine.state.consecutive_errors or 0),
            "last_error": self._engine.state.last_error,
            "flags": flags,
            "delay_seconds": self._engine.config.delay_seconds,
            # dynamic_state per-direction delay overrides (None when unset); the
            # card shows separate on/off rows for dynamic_state, single Delay else.
            "delay_on_seconds": self._engine.config.delay_on_seconds,
            "delay_off_seconds": self._engine.config.delay_off_seconds,
            "debounce_enabled": self._engine.config.debounce_enabled,
            "debounce_seconds": self._engine.config.debounce_seconds,
            # verify-after-enforce is state-mode only; the card shows the row
            # only for state modes, so publish the flag unconditionally and let
            # the card gate on mode.
            "verify_enabled": self._engine.config.verify_enabled,
            "rate_limit_enabled": self._engine.config.max_enforcements_per_minute != 0,
            "max_enforcements_per_minute": self._engine.config.max_enforcements_per_minute,
            "pending_enforcement_due": {
                eid: due.isoformat()
                for eid, due in self._engine.pending_enforcement_due().items()
            },
            "cooldown_ends": {
                eid: end.isoformat()
                for eid, end in self._engine.cooldown_ends().items()
            },
            "last_triggered_by": self._engine.state.last_triggered_user_id,
            "last_triggered_entity": self._engine.state.last_triggered_entity,
            # Engine-judged per-target compliance (True/False/None=not judged);
            # the card's ✓/⚠ reads this instead of re-deriving it in JS.
            "target_compliance": self._engine.target_compliance(),
            "target_outcomes": {
                eid: {**o, "at": o["at"].isoformat()}
                for eid, o in self._engine.state.target_outcomes.items()
            },
        }


class EntityGuardLastEnforcedSensor(EntityGuardSensor):
    """Sensor exposing the last enforcement timestamp."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the last enforced sensor."""
        super().__init__(entry, engine, "last_enforced", "last_enforced")

    @property
    def native_value(self) -> datetime | None:
        """Return last enforcement timestamp."""
        return self._engine.state.last_enforced


class EntityGuardEnforcementCountTodaySensor(EntityGuardSensor):
    """Sensor exposing today's enforcement count."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the today counter sensor."""
        super().__init__(
            entry, engine, "enforcement_count_today", "enforcement_count_today"
        )

    @property
    def native_value(self) -> int:
        """Return today's enforcement count."""
        return int(self._engine.state.enforcement_count_today or 0)


class EntityGuardEnforcementCountTotalSensor(EntityGuardSensor):
    """Sensor exposing total enforcement count."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the total counter sensor."""
        super().__init__(
            entry, engine, "enforcement_count_total", "enforcement_count_total"
        )

    @property
    def native_value(self) -> int:
        """Return total enforcement count."""
        return int(self._engine.state.enforcement_count_total or 0)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return counter start metadata.

        `counter_since` is when the current total-counter window opened —
        either rule creation (first setup) or the last Clear History reset.
        `counter_days` is a convenience derived value for card templates.
        """
        since = self._engine.state.counter_total_since
        if since is None:
            return {"counter_since": None, "counter_days": None}
        # Defensive: if a persisted value came back naive (e.g. externally
        # edited blob), coerce to UTC so subtraction with dt_util.now() never
        # raises. Normal writes always emit tz-aware isoformat strings.
        if since.tzinfo is None:
            since = since.replace(tzinfo=dt_util.UTC)
        return {
            "counter_since": since.isoformat(),
            "counter_days": max(0, (dt_util.now() - since).days),
        }


class EntityGuardSkipCountTodaySensor(EntityGuardSensor):
    """Sensor exposing today's skip count (triggers the rule did not act on)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the today skip-counter sensor."""
        super().__init__(entry, engine, "skip_count_today", "skip_count_today")

    @property
    def native_value(self) -> int:
        """Return today's skip count."""
        return int(self._engine.state.skip_count_today or 0)


class EntityGuardSkipCountTotalSensor(EntityGuardSensor):
    """Sensor exposing total skip count (triggers the rule did not act on)."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the total skip-counter sensor."""
        super().__init__(entry, engine, "skip_count_total", "skip_count_total")

    @property
    def native_value(self) -> int:
        """Return total skip count."""
        return int(self._engine.state.skip_count_total or 0)


class EntityGuardCooldownRemainingSensor(EntityGuardSensor):
    """Sensor exposing remaining cooldown time in seconds."""

    _attr_native_unit_of_measurement = "s"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the cooldown remaining sensor."""
        super().__init__(entry, engine, "cooldown_remaining", "cooldown_remaining")

    @property
    def native_value(self) -> int:
        """Return remaining cooldown seconds."""
        return int(self._engine.cooldown_remaining_seconds() or 0)


class EntityGuardCooldownEndsSensor(EntityGuardSensor):
    """Timestamp sensor: when the rule's cooldown ends (None when none is live).

    Unlike cooldown_remaining (a one-shot value written at cooldown start and 0
    at expiry), an absolute timestamp lets HA render a live countdown natively
    with no per-second state writes. Multi-target rules report the LATEST
    per-target end, matching cooldown_remaining and the card.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the cooldown ends sensor."""
        super().__init__(entry, engine, "cooldown_ends", "cooldown_ends")

    @property
    def native_value(self) -> datetime | None:
        """Return the latest live cooldown end, or None when none is live."""
        return max(self._engine.cooldown_ends().values(), default=None)


class EntityGuardSafetyStatusSensor(EntityGuardSensor):
    """Sensor reporting safety acknowledgement state."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = ["acknowledged", "not_acknowledged"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the safety status sensor."""
        super().__init__(entry, engine, "safety_status", "safety_status")

    @property
    def native_value(self) -> str:
        """Return acknowledgement state."""
        config = getattr(self._engine, "config", None)
        acknowledged = bool(getattr(config, "safety_acknowledged", False))
        return "acknowledged" if acknowledged else "not_acknowledged"


class EntityGuardSuppressedUntilSensor(EntityGuardSensor):
    """Sensor exposing the suppression end timestamp."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the suppressed until sensor."""
        super().__init__(entry, engine, "suppressed_until", "suppressed_until")

    @property
    def native_value(self) -> datetime | None:
        """Return suppression end timestamp."""
        return self._engine.state.suppressed_until

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return suppression metadata."""
        return {"reason": self._engine.state.suppression_reason}


class EntityGuardRuleIdSensor(EntityGuardSensor):
    """Diagnostic sensor exposing the rule's stable rule ID."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry: ConfigEntry, engine: RuleEngine) -> None:
        """Initialize the rule ID sensor."""
        super().__init__(entry, engine, "rule_id", "rule_id")

    @property
    def native_value(self) -> str:
        """Return the stable rule ID (unique_id) — the same value carried as
        rule_id on every entity_guard_* event and by list_rules, so copying
        this sensor's state filters those events correctly."""
        return self._engine.config.unique_id
