"""PR E status package: cooldown-expiry rearm (G-201/F-035), cooldown-end re-check
(F-010/B-3 option a) and sticky ERROR (F-011/P-009/F-033).

Every test drives a REAL config entry through hass.config_entries (real store,
real platforms, real status sensor, real switches/buttons/services, real state
listeners). Time moves with freezer + async_fire_time_changed so the engine's
dt_util.now() and HA's timers agree. Only the target's own light service is a
test double (records calls, optionally raises) — that is the device, not EG.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.entity_guard.const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_RULE,
    ERROR_THRESHOLD,
    STARTUP_GRACE_PERIOD_SECONDS,
    STATUS_ARMED,
    STATUS_CONDITIONAL,
    STATUS_COOLDOWN,
    STATUS_DISABLED,
    STATUS_ERROR,
    STATUS_MASTER_DISABLED,
    STATUS_STARTING,
    STATUS_SUPPRESSED,
    STATUS_VERIFYING,
)
from custom_components.entity_guard.rule_engine import signal_for_rule

STATUS = "sensor.r_status"
IN_COOLDOWN = "binary_sensor.r_in_cooldown"
ENABLED = "switch.r_enabled"
MASTER = "switch.entity_guard_hub_master_enabled"
FORCE = "button.r_test_enforce"
CLEAR_HISTORY = "button.r_clear_history_counters"
RESET = "button.r_reset_cooldowns"
MAX_PER_MIN = "number.r_max_enforcements_per_minute"
GRACE = STARTUP_GRACE_PERIOD_SECONDS + 1
DEBOUNCE = 300


@pytest.fixture(autouse=True)
def _no_card():
    # Lovelace card install is frontend plumbing unrelated to the engine.
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        yield


class FakeLight:
    """light.turn_on/turn_off device double: records calls, optionally raises."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.calls: list[ServiceCall] = []
        self.fail = False
        # Awaited inside the call (before a raise): lets a test flip a switch
        # while EG is parked in the service-call await.
        self.during = None
        for svc in ("turn_on", "turn_off"):
            hass.services.async_register("light", svc, self._handle)

    async def _handle(self, call: ServiceCall) -> None:
        self.calls.append(call)
        if self.during is not None:
            await self.during()
        if self.fail:
            raise HomeAssistantError("device boom")

    def count(self, entity_id: str = "light.test") -> int:
        return sum(
            1
            for c in self.calls
            if entity_id in (c.data.get("entity_id") or [])
            or c.data.get("entity_id") == entity_id
        )


def _rule_data(**over) -> dict:
    data = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": "r1",
        "rule_name": "R",
        "target_entities": ["light.test"],
        "mode": "fixed_state",
        "trigger_states": ["on"],
        "target_state": "off",
        "delay_seconds": 0,
        "flags": [],
        "debounce_enabled": True,
        "debounce_seconds": DEBOUNCE,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
    }
    data.update(over)
    return data


async def _tick(hass: HomeAssistant, freezer, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, state: str, attrs=None) -> None:
    hass.states.async_set(entity_id, state, attrs)
    await hass.async_block_till_done()


async def _setup(hass: HomeAssistant, freezer, **over) -> MockConfigEntry:
    """Real hub + rule entry setup, then run out the startup grace."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB}, title="Hub"
    ).add_to_hass(hass)
    rule = MockConfigEntry(
        domain=DOMAIN, data=_rule_data(**over), title="R", unique_id="r1"
    )
    rule.add_to_hass(hass)
    assert await hass.config_entries.async_setup(rule.entry_id)
    await hass.async_block_till_done()
    await _tick(hass, freezer, GRACE)
    return rule


def _engine(hass: HomeAssistant, rule: MockConfigEntry):
    return hass.data[DOMAIN]["engines"][rule.entry_id]


def _status(hass: HomeAssistant) -> str:
    return hass.states.get(STATUS).state


async def _press(hass: HomeAssistant, button: str) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )
    await hass.async_block_till_done()


async def _switch(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()


async def _suppress(hass: HomeAssistant, minutes: float) -> None:
    await hass.services.async_call(
        DOMAIN,
        "suppress",
        {"rule_id": "r1", "duration_minutes": minutes},
        blocking=True,
    )
    await hass.async_block_till_done()


async def _enforce_then_comply(hass, freezer, light) -> None:
    """Drift → EG enforces (cooldown starts) → device complies."""
    await _set(hass, "light.test", "on")
    assert light.count() == 1
    await _set(hass, "light.test", "off")
    assert _status(hass) == STATUS_COOLDOWN


# ===========================================================================
# G-201 / F-035 — cooldown-expiry timer re-armed on every arming edge
# ===========================================================================


async def test_reload_mid_cooldown_rearms_expiry_timer(hass: HomeAssistant, freezer):
    """Options-edit reload mid-cooldown: grace-done re-arms the expiry repaint."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)

    await _tick(hass, freezer, 30)
    assert await hass.config_entries.async_reload(rule.entry_id)
    await hass.async_block_till_done()
    await _tick(hass, freezer, GRACE)
    engine = _engine(hass, rule)
    assert _status(hass) == STATUS_COOLDOWN
    assert "light.test" in engine._cooldown_broadcast_unsubs

    await _tick(hass, freezer, DEBOUNCE - 30 - GRACE + 1)
    assert _status(hass) == STATUS_ARMED
    assert hass.states.get(IN_COOLDOWN).state == "off"


async def test_restart_mid_cooldown_rearms_expiry_timer(hass: HomeAssistant, freezer):
    """HA restart mid-cooldown: cooldowns reload from the persisted store into a
    brand-new store + engine, and grace-done re-arms the expiry repaint."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)

    await _tick(hass, freezer, 30)
    old_store = hass.data[DOMAIN]["storage"]
    assert await hass.config_entries.async_unload(rule.entry_id)
    await old_store.async_save_now()
    # Fresh process: the store is lazily rebuilt from disk on the next setup.
    del hass.data[DOMAIN]["storage"]
    assert await hass.config_entries.async_setup(rule.entry_id)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN]["storage"] is not old_store

    await _tick(hass, freezer, GRACE)
    assert _status(hass) == STATUS_COOLDOWN
    assert "light.test" in _engine(hass, rule)._cooldown_broadcast_unsubs
    await _tick(hass, freezer, DEBOUNCE - 30 - GRACE + 1)
    assert _status(hass) == STATUS_ARMED


async def test_reenable_while_suppressed_rearms_expiry_timer(
    hass: HomeAssistant, freezer
):
    """F-035: re-enable while SUPPRESSED masks COOLDOWN; the timer must still be
    re-armed so COOLDOWN flips to ARMED after the suppression ends."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)

    await _suppress(hass, 2)
    await _switch(hass, ENABLED, False)
    await _switch(hass, ENABLED, True)
    assert _status(hass) == STATUS_SUPPRESSED
    assert "light.test" in _engine(hass, rule)._cooldown_broadcast_unsubs

    await _tick(hass, freezer, 121)
    assert _status(hass) == STATUS_COOLDOWN
    await _tick(hass, freezer, DEBOUNCE - 121 + 1)
    assert _status(hass) == STATUS_ARMED


async def test_master_on_while_suppressed_rearms_expiry_timer(
    hass: HomeAssistant, freezer
):
    """Master-ON twin of the masked re-enable, via the real hub master switch."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)

    await _suppress(hass, 2)
    await _switch(hass, MASTER, False)
    assert _engine(hass, rule)._cooldown_broadcast_unsubs == {}
    await _switch(hass, MASTER, True)
    assert _status(hass) == STATUS_SUPPRESSED
    assert "light.test" in _engine(hass, rule)._cooldown_broadcast_unsubs

    await _tick(hass, freezer, 121)
    assert _status(hass) == STATUS_COOLDOWN
    await _tick(hass, freezer, DEBOUNCE - 121 + 1)
    assert _status(hass) == STATUS_ARMED


async def test_rearm_gated_on_enabled_and_master(hass: HomeAssistant, freezer):
    """No timer for an inactive rule: re-enable under master-off and master-on
    with the rule disabled arm nothing; the edge that makes it active arms it."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)
    engine = _engine(hass, rule)

    await _switch(hass, MASTER, False)
    await _switch(hass, ENABLED, False)
    await _switch(hass, ENABLED, True)  # rule on, master still off
    assert engine._cooldown_broadcast_unsubs == {}
    await _switch(hass, ENABLED, False)
    await _switch(hass, MASTER, True)  # master on, rule still off
    assert engine._cooldown_broadcast_unsubs == {}
    await _switch(hass, ENABLED, True)  # now active
    assert "light.test" in engine._cooldown_broadcast_unsubs


# ===========================================================================
# F-010 / B-3 (a) — lockout kept, target re-checked once when cooldown ends
# ===========================================================================


async def test_drift_during_cooldown_reenforced_once_at_expiry(
    hass: HomeAssistant, freezer
):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)

    await _tick(hass, freezer, 10)
    await _set(hass, "light.test", "on")  # drift inside the lockout
    assert light.count() == 1
    assert _status(hass) == STATUS_COOLDOWN

    await _tick(hass, freezer, DEBOUNCE - 10 - 1)
    assert light.count() == 1  # still locked out
    await _tick(hass, freezer, 2)
    assert light.count() == 2  # exactly one re-check enforce at expiry


async def test_compliant_at_expiry_no_enforce(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)
    await _tick(hass, freezer, DEBOUNCE + 1)
    assert light.count() == 1
    assert _status(hass) == STATUS_ARMED


async def test_reload_mid_cooldown_drift_enforced_at_expiry(
    hass: HomeAssistant, freezer
):
    """B-3 caveat 2: after a reload the re-armed timer (G-201) drives the
    re-check; the grace-end sweep itself is still locked out."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer)
    await _set(hass, "light.test", "on")  # enforced; device ignores the command
    assert light.count() == 1

    await _tick(hass, freezer, 30)
    assert await hass.config_entries.async_reload(rule.entry_id)
    await hass.async_block_till_done()
    await _tick(hass, freezer, GRACE)
    assert light.count() == 1  # grace sweep hit the cooldown lockout
    await _tick(hass, freezer, DEBOUNCE - 30 - GRACE + 1)
    assert light.count() == 2


@pytest.mark.parametrize("gate", ["disabled", "master_off", "suppressed"])
async def test_expiry_recheck_guarded(hass: HomeAssistant, freezer, gate):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)
    await _set(hass, "light.test", "on")  # drift inside the lockout

    if gate == "disabled":
        await _switch(hass, ENABLED, False)
    elif gate == "master_off":
        await _switch(hass, MASTER, False)
    else:
        await _suppress(hass, 30)
    await _tick(hass, freezer, DEBOUNCE + 1)
    assert light.count() == 1


async def test_expiry_recheck_skips_removed_target(hass: HomeAssistant, freezer):
    """A restored cooldown for an entity no longer in the rule's targets (options
    edit) must not make the expiry re-check command that entity."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _set(hass, "light.other", "off")
    rule = await _setup(hass, freezer, target_entities=["light.test", "light.other"])
    await _set(hass, "light.other", "on")  # enforced, device ignores it
    assert light.count("light.other") == 1

    hass.config_entries.async_update_entry(
        rule, options={"target_entities": ["light.test"]}
    )
    await hass.async_block_till_done()
    await _tick(hass, freezer, GRACE)
    assert "light.other" in _engine(hass, rule)._state.cooldowns
    await _tick(hass, freezer, DEBOUNCE)
    assert light.count("light.other") == 1


# P-011: Reset cooldowns ends the lockout early → same guarded re-check as expiry.


async def test_reset_cooldowns_rechecks_drifted_target_once(
    hass: HomeAssistant, freezer
):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)
    await _tick(hass, freezer, 10)
    await _set(hass, "light.test", "on")  # drift inside the lockout
    assert light.count() == 1

    await _press(hass, RESET)
    assert light.count() == 2  # re-enforced once, not waiting for expiry
    await _set(hass, "light.test", "off")  # device complies this time
    await _tick(hass, freezer, DEBOUNCE + 1)
    assert light.count() == 2  # the old expiry timer was cancelled: no extra call


async def test_reset_cooldowns_compliant_target_no_call(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)
    await _press(hass, RESET)
    assert light.count() == 1


@pytest.mark.parametrize("gate", ["disabled", "master_off", "suppressed"])
async def test_reset_cooldowns_recheck_guarded(hass: HomeAssistant, freezer, gate):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _enforce_then_comply(hass, freezer, light)
    await _set(hass, "light.test", "on")  # drift inside the lockout
    if gate == "disabled":
        await _switch(hass, ENABLED, False)
    elif gate == "master_off":
        await _switch(hass, MASTER, False)
    else:
        await _suppress(hass, 30)
    await _press(hass, RESET)
    assert light.count() == 1


async def test_reset_cooldowns_skips_removed_target(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _set(hass, "light.other", "off")
    rule = await _setup(hass, freezer, target_entities=["light.test", "light.other"])
    await _set(hass, "light.other", "on")  # enforced, device ignores it
    hass.config_entries.async_update_entry(
        rule, options={"target_entities": ["light.test"]}
    )
    await hass.async_block_till_done()
    await _tick(hass, freezer, GRACE)
    await _press(hass, RESET)
    assert light.count("light.other") == 1


# ===========================================================================
# F-011 / P-009 / F-033 — sticky ERROR, 1-success recovery
# ===========================================================================


async def _drive_to_error(hass, light, entity_id="light.test", state="on") -> None:
    light.fail = True
    for n in range(ERROR_THRESHOLD):
        await _set(hass, entity_id, state, {"n": n})
    assert _status(hass) == STATUS_ERROR
    light.fail = False


def _errors(hass, rule) -> int:
    return _engine(hass, rule)._state.consecutive_errors


class StatusLog:
    """Records every state the status sensor writes once started.

    A final-status assert misses an ERROR -> ARMED -> ERROR flicker (a later
    repaint restores ERROR from the persisted streak); the recorder sees it.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.states: list[str] | None = None
        hass.bus.async_listen(EVENT_STATE_CHANGED, self._on)

    def start(self) -> None:
        self.states = []

    @callback
    def _on(self, event: Event) -> None:
        eid = event.data["entity_id"]
        new = event.data["new_state"]
        if self.states is None or new is None:
            return
        if eid.startswith("sensor.") and eid.endswith("_status"):
            self.states.append(new.state)

    def assert_never_armed(self) -> None:
        assert self.states is not None
        assert STATUS_ARMED not in self.states, self.states


async def test_hand_fix_does_not_clear_error(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)

    await _set(hass, "light.test", "off")  # user fixes the device by hand
    assert _status(hass) == STATUS_ERROR
    assert _errors(hass, rule) == ERROR_THRESHOLD
    await _set(hass, "light.test", "off", {"tick": 1})  # any other event
    assert _status(hass) == STATUS_ERROR
    assert _errors(hass, rule) == ERROR_THRESHOLD
    # Only an EG success clears it — and one is enough.
    await _set(hass, "light.test", "on")
    assert _status(hass) == STATUS_ARMED
    assert _errors(hass, rule) == 0


async def test_error_clears_after_one_success(hass: HomeAssistant, freezer):
    """No hand fix: the target stays drifted and one Force-press success
    (the device accepts the call this time) clears ERROR."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)
    assert hass.states.get("light.test").state == "on"

    await _press(hass, FORCE)
    assert light.count() == ERROR_THRESHOLD + 1
    assert _status(hass) == STATUS_ARMED
    assert _errors(hass, rule) == 0
    assert _engine(hass, rule)._state.last_error is None


async def test_failure_while_in_error_keeps_error(hass: HomeAssistant, freezer):
    """A 4th failure (no success yet) keeps ERROR; the next success clears it."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)
    light.fail = True
    await _set(hass, "light.test", "on", {"fail": 4})
    assert _status(hass) == STATUS_ERROR
    assert _errors(hass, rule) == ERROR_THRESHOLD + 1
    light.fail = False
    await _set(hass, "light.test", "on", {"ok": 1})
    assert _status(hass) == STATUS_ARMED


@pytest.mark.parametrize("prior", [0, ERROR_THRESHOLD - 1], ids=["below", "at"])
@pytest.mark.parametrize(
    ("switch", "expected"),
    [(ENABLED, STATUS_DISABLED), (MASTER, STATUS_MASTER_DISABLED)],
    ids=["disable", "master_off"],
)
async def test_failure_tail_honours_disable_during_await(
    hass: HomeAssistant, freezer, prior, switch, expected
):
    """_record_failure twin of the success tail: a disable / master off that
    lands while the failing service call is parked in its await must end
    DISABLED / MASTER_DISABLED — not ARMED (below threshold) or ERROR (the
    failure that reaches it). The streak still counts: re-enable shows it."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    light.fail = True
    for n in range(prior):
        await _set(hass, "light.test", "on", {"n": n})

    async def _flip_off() -> None:
        # No block_till_done here: we are inside EG's own awaited call.
        light.during = None
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": switch}, blocking=True
        )

    light.during = _flip_off
    await _set(hass, "light.test", "on", {"during": 1})
    assert light.count() == prior + 1
    assert _status(hass) == expected
    assert _errors(hass, rule) == prior + 1

    await _set(hass, "light.test", "off")  # compliant: re-enable sweep is a no-op
    await _switch(hass, switch, True)
    assert light.count() == prior + 1
    in_error = prior + 1 >= ERROR_THRESHOLD
    assert _status(hass) == (STATUS_ERROR if in_error else STATUS_ARMED)


async def test_three_new_failures_after_recovery_error_again(
    hass: HomeAssistant, freezer
):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)
    await _set(hass, "light.test", "on", {"ok": 1})
    assert _status(hass) == STATUS_ARMED

    light.fail = True
    for n in range(ERROR_THRESHOLD - 1):
        await _set(hass, "light.test", "on", {"again": n})
        assert _status(hass) == STATUS_ARMED
        assert _errors(hass, rule) == n + 1
    await _set(hass, "light.test", "on", {"again": "last"})
    assert _status(hass) == STATUS_ERROR
    assert _errors(hass, rule) == ERROR_THRESHOLD


async def test_clear_history_clears_error(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)
    await _press(hass, CLEAR_HISTORY)
    assert _status(hass) == STATUS_ARMED
    assert _errors(hass, rule) == 0


async def test_error_sticky_on_flag_events(hass: HomeAssistant, freezer):
    """Flag satisfied-tick (:632) and flag unmet (:614) repaints keep ERROR."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _set(hass, "input_boolean.home", "on")
    await _setup(
        hass,
        freezer,
        debounce_enabled=False,
        flags=[{"entity": "input_boolean.home", "match_state": "on"}],
    )
    await _drive_to_error(hass, light)
    # Hand fix first: the satisfied-tick sweep must find a compliant target, or
    # its EG success would (rightly) clear ERROR and mask the repaint site.
    await _set(hass, "light.test", "off")

    await _set(hass, "input_boolean.home", "on", {"tick": 1})
    assert _status(hass) == STATUS_ERROR
    await _set(hass, "input_boolean.home", "off")
    assert _status(hass) == STATUS_ERROR
    await _set(hass, "input_boolean.home", "on")
    assert _status(hass) == STATUS_ERROR


async def test_error_sticky_on_source_tick(hass: HomeAssistant, freezer):
    """dynamic_state source tick (:653) keeps ERROR; source_offline skip inside
    _enforce (forced) keeps ERROR too — never flickering through ARMED."""
    log = StatusLog(hass)
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _set(hass, "binary_sensor.motion", "off")
    await _setup(
        hass,
        freezer,
        debounce_enabled=False,
        mode="dynamic_state",
        trigger_states=[],
        target_state=None,
        source_entity="binary_sensor.motion",
        follow_invert=False,
        source_value_from="state",
    )
    await _drive_to_error(hass, light, "binary_sensor.motion", "on")
    log.start()

    await _set(hass, "light.test", "on")  # hand fix
    assert _status(hass) == STATUS_ERROR
    await _set(hass, "binary_sensor.motion", "on", {"tick": 1})
    assert _status(hass) == STATUS_ERROR

    await _set(hass, "binary_sensor.motion", "unavailable")
    await _press(hass, FORCE)  # _enforce → source_offline skip
    assert _status(hass) == STATUS_ERROR
    log.assert_never_armed()


async def test_error_sticky_on_dynamic_attribute_source_unavailable(
    hass: HomeAssistant, freezer
):
    """_enforce source_value_unavailable skip keeps ERROR."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "on", {"brightness": 10})
    await _set(hass, "input_number.level", "100")
    await _setup(
        hass,
        freezer,
        debounce_enabled=False,
        mode="dynamic_attribute",
        trigger_states=[],
        target_state=None,
        attribute="brightness",
        source_entity="input_number.level",
        source_value_from="state",
    )
    await _drive_to_error(hass, light, "input_number.level", "100")

    await _set(hass, "input_number.level", "unavailable")
    await _press(hass, FORCE)
    assert _status(hass) == STATUS_ERROR


async def test_error_sticky_on_color_skips(hass: HomeAssistant, freezer):
    """Color skips keep ERROR: in async_evaluate, and inside _enforce on a
    forced press. Force bypasses only the off-target skip (light_off), not
    light_unavailable / attribute_unavailable: HA would drop a call to an
    unavailable light, and a no-op must not clear ERROR."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "on", {"rgb_color": [255, 0, 0]})
    await _setup(
        hass,
        freezer,
        debounce_enabled=False,
        mode="fixed_attribute",
        trigger_states=[],
        target_state=None,
        attribute="rgb_color",
        target_value=[255, 0, 0],
    )
    light.fail = True
    for n in range(ERROR_THRESHOLD):
        await _set(hass, "light.test", "on", {"rgb_color": [0, 0, 255], "n": n})
    assert _status(hass) == STATUS_ERROR
    light.fail = False

    await _set(hass, "light.test", "off")  # evaluate skip: light_off
    assert _status(hass) == STATUS_ERROR

    sent = light.count()
    await _set(hass, "light.test", "unavailable")
    await _press(hass, FORCE)  # _enforce color skip: light_unavailable
    assert _status(hass) == STATUS_ERROR
    await _set(hass, "light.test", "on")  # on, no rgb_color
    await _press(hass, FORCE)  # _enforce color skip: attribute_unavailable
    assert _status(hass) == STATUS_ERROR
    assert light.count() == sent


async def test_error_sticky_on_no_service_mapping(hass: HomeAssistant, freezer):
    """Automatic path: the unmapped target drifts on its own (no Force, no
    later repaint) → _enforce's no_service_mapping skip keeps ERROR. "off" is
    not among the input_select's options, so it has no service mapping."""
    log = StatusLog(hass)
    light = FakeLight(hass)
    sel_attrs = {"options": ["on", "eco"]}
    await _set(hass, "light.test", "off")
    await _set(hass, "input_select.mode", "eco", sel_attrs)
    rule = await _setup(
        hass,
        freezer,
        debounce_enabled=False,
        target_entities=["light.test", "input_select.mode"],
    )
    await _drive_to_error(hass, light)
    log.start()
    skips = _engine(hass, rule)._state.skip_count_total

    await _set(hass, "input_select.mode", "on", sel_attrs)  # drift → no mapping
    assert _engine(hass, rule)._state.skip_count_total == skips + 1
    assert _status(hass) == STATUS_ERROR
    log.assert_never_armed()


async def test_error_sticky_on_member_unavailable(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    members = {"entity_id": ["light.m1", "light.m2"]}
    await _set(hass, "light.m1", "on")
    await _set(hass, "light.m2", "on")
    await _set(hass, "light.grp", "off", members)
    await _setup(hass, freezer, debounce_enabled=False, target_entities=["light.grp"])
    light.fail = True
    for n in range(ERROR_THRESHOLD):
        await _set(hass, "light.grp", "on", {**members, "n": n})
    assert _status(hass) == STATUS_ERROR

    # A member dies; the group aggregate reads off (reached) but the call raises.
    await _set(hass, "light.m1", "off")
    await _set(hass, "light.m2", "unavailable")
    await _set(hass, "light.grp", "off", members)
    await _press(hass, FORCE)
    assert _status(hass) == STATUS_ERROR


async def test_error_sticky_on_suppressed_event(hass: HomeAssistant, freezer):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)
    await _suppress(hass, 10)
    assert _status(hass) == STATUS_ERROR
    await _set(hass, "light.test", "on", {"x": 1})
    assert _status(hass) == STATUS_ERROR


async def test_error_sticky_on_cooldown_hit(hass: HomeAssistant, freezer):
    """F-033 site: a drift inside the cooldown (:697) keeps ERROR."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer)
    await _set(hass, "light.test", "on")  # success → cooldown (device ignores it)
    assert _status(hass) == STATUS_COOLDOWN
    light.fail = True
    for _ in range(ERROR_THRESHOLD):  # forced enforces bypass the cooldown
        await _press(hass, FORCE)
    assert _status(hass) == STATUS_ERROR  # failures set no new cooldown
    await _set(hass, "light.test", "on", {"drift": 1})  # cooldown branch
    assert light.count() == 1 + ERROR_THRESHOLD
    assert _status(hass) == STATUS_ERROR


async def test_error_sticky_on_pending_delay(hass: HomeAssistant, freezer):
    """A delayed trigger (:718) must not repaint ERROR as PENDING; the delayed
    enforce's success then clears it (1-success recovery)."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False, delay_seconds=5)
    light.fail = True
    for n in range(ERROR_THRESHOLD):
        await _set(hass, "light.test", "on", {"n": n})
        await _tick(hass, freezer, 6)
    assert _status(hass) == STATUS_ERROR
    light.fail = False

    await _set(hass, "light.test", "on", {"delayed": 1})
    assert _status(hass) == STATUS_ERROR
    assert _engine(hass, rule)._pending_enforcements  # countdown still armed
    await _tick(hass, freezer, 6)
    assert light.count() == ERROR_THRESHOLD + 1
    assert _status(hass) == STATUS_ARMED
    assert _errors(hass, rule) == 0


async def test_error_sticky_on_loop_protection(hass: HomeAssistant, freezer):
    """Rate-limit trip while in ERROR keeps ERROR (outranks SUPPRESSED, same as a
    manual suppress); the suppression itself still applies."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(
        hass, freezer, debounce_enabled=False, max_enforcements_per_minute=3
    )
    await _set(hass, "light.test", "on", {"ok": 1})
    await _set(hass, "light.test", "on", {"ok": 2})  # rate window: 2
    await _drive_to_error(hass, light)  # failures don't fill the rate window
    # User lowers the limit live (slider, no reload) → the next trigger trips.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": MAX_PER_MIN, "value": 2},
        blocking=True,
    )
    await hass.async_block_till_done()
    await _set(hass, "light.test", "on", {"loop": 1})
    assert light.count() == 2 + ERROR_THRESHOLD  # tripped, not enforced
    engine = _engine(hass, rule)
    assert engine._state.suppressed_until is not None
    assert _status(hass) == STATUS_ERROR


async def test_cooldown_hit_keeps_verifying(hass: HomeAssistant, freezer):
    """F-033: the cooldown branch must not hide an outstanding verify."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _setup(hass, freezer, verify_enabled=True)
    assert light.count() == 0
    await _set(hass, "light.test", "on")  # enforced, device ignores → verify armed
    assert light.count() == 1
    assert _status(hass) == STATUS_VERIFYING
    await _set(hass, "light.test", "on", {"drift": 1})  # cooldown branch
    assert _status(hass) == STATUS_VERIFYING


# ===========================================================================
# F-011 — the delayed-enforce _fire early returns (skip / not triggered /
# conditions unmet) keep a sticky ERROR
# ===========================================================================


class TimerRace:
    """State listener registered BEFORE EG's own (so it runs first).

    On `entity_id`'s next state change it moves the clock past the delay and fires
    due timers, so EG's real delayed-enforce _fire runs against the NEW state before
    EG's state listener has re-evaluated it — the countdown ending in the same tick
    as the change (e.g. an automation listener running as the delay expires). This
    is the only way the _fire re-check branches are reached: every state change
    otherwise cancels the pending enforce in async_evaluate first.
    """

    def __init__(self, hass: HomeAssistant, freezer) -> None:
        self._hass = hass
        self._freezer = freezer
        self._entity_id: str | None = None
        self.fired = False
        hass.bus.async_listen(EVENT_STATE_CHANGED, self._on)

    def arm(self, entity_id: str) -> None:
        self._entity_id = entity_id

    @callback
    def _on(self, event: Event) -> None:
        if event.data["entity_id"] != self._entity_id:
            return
        self._entity_id = None
        self._freezer.tick(timedelta(seconds=6))
        async_fire_time_changed(self._hass)
        self.fired = True


_HOME_FLAG = [{"entity": "input_boolean.home", "match_state": "on"}]
_RGB = {
    "mode": "fixed_attribute",
    "trigger_states": [],
    "target_state": None,
    "attribute": "rgb_color",
    "target_value": [255, 0, 0],
}


@pytest.mark.parametrize(
    ("over", "baseline", "drift", "change"),
    [
        # _trigger_decision skip (color skip light_off) at _fire time
        (_RGB, {"rgb_color": [255, 0, 0]}, {"rgb_color": [0, 0, 255]}, "light_off"),
        # not triggered at _fire time (target compliant again)
        ({}, None, None, "light_off"),
        # conditions unmet at _fire time
        ({"flags": _HOME_FLAG}, None, None, "flag_off"),
    ],
    ids=["skip", "not_triggered", "conditions_unmet"],
)
async def test_error_sticky_on_delayed_fire_early_return(
    hass: HomeAssistant, freezer, over, baseline, drift, change
):
    race = TimerRace(hass, freezer)  # before setup → runs before EG's listener
    log = StatusLog(hass)
    light = FakeLight(hass)
    await _set(hass, "light.test", "on" if baseline else "off", baseline)
    await _set(hass, "input_boolean.home", "on")
    rule = await _setup(hass, freezer, debounce_enabled=False, delay_seconds=5, **over)
    engine = _engine(hass, rule)
    light.fail = True
    for n in range(ERROR_THRESHOLD):
        await _set(hass, "light.test", "on", {**(drift or {}), "n": n})
        await _tick(hass, freezer, 6)
    assert _status(hass) == STATUS_ERROR
    light.fail = False
    log.start()

    await _set(hass, "light.test", "on", {**(drift or {}), "delayed": 1})
    assert engine._pending_enforcements  # countdown armed
    if change == "flag_off":
        race.arm("input_boolean.home")
        await _set(hass, "input_boolean.home", "off")
    else:
        race.arm("light.test")
        await _set(hass, "light.test", "off")
    assert race.fired
    assert not engine._pending_enforcements
    assert light.count() == ERROR_THRESHOLD  # _fire did not enforce
    assert _status(hass) == STATUS_ERROR
    assert _errors(hass, rule) == ERROR_THRESHOLD
    log.assert_never_armed()


# ===========================================================================
# F-011 Q3: ERROR survives an inactive cycle. DISABLED / MASTER_DISABLED /
# STARTING overwrite the painted status; the persisted consecutive_errors
# streak keeps the rule in ERROR once it is active again.
# ===========================================================================


@pytest.mark.parametrize(
    "cycle", ["disable_enable", "master_off_on", "reload", "restart"]
)
async def test_error_survives_inactive_cycle(hass: HomeAssistant, freezer, cycle):
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    rule = await _setup(hass, freezer, debounce_enabled=False)
    await _drive_to_error(hass, light)
    await _set(hass, "light.test", "off")

    if cycle == "disable_enable":
        await _switch(hass, ENABLED, False)
        await _switch(hass, ENABLED, True)
    elif cycle == "master_off_on":
        await _switch(hass, MASTER, False)
        await _switch(hass, MASTER, True)
    elif cycle == "reload":
        assert await hass.config_entries.async_reload(rule.entry_id)
        await hass.async_block_till_done()
        await _tick(hass, freezer, GRACE)
    else:
        old_store = hass.data[DOMAIN]["storage"]
        assert await hass.config_entries.async_unload(rule.entry_id)
        await old_store.async_save_now()
        del hass.data[DOMAIN]["storage"]
        assert await hass.config_entries.async_setup(rule.entry_id)
        await hass.async_block_till_done()
        await _tick(hass, freezer, GRACE)

    assert _errors(hass, rule) == ERROR_THRESHOLD
    assert _status(hass) == STATUS_ERROR
    await _set(hass, "light.test", "on", {"ok": 1})  # one EG success clears it
    assert _status(hass) == STATUS_ARMED
    assert _errors(hass, rule) == 0


# ===========================================================================
# F-034 / B-8 (a) — startup grace is truly dormant: a flag event keeps
# STARTING and enforces nothing (incl. a flag∩target entity); the card's flag
# rows still get a broadcast; the grace-end sweep checks everything once.
# ===========================================================================


async def _setup_in_grace(hass: HomeAssistant, **over) -> MockConfigEntry:
    """Real hub + rule entry setup, left INSIDE the startup grace."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB}, title="Hub"
    ).add_to_hass(hass)
    rule = MockConfigEntry(
        domain=DOMAIN, data=_rule_data(**over), title="R", unique_id="r1"
    )
    rule.add_to_hass(hass)
    assert await hass.config_entries.async_setup(rule.entry_id)
    await hass.async_block_till_done()
    assert _status(hass) == STATUS_STARTING
    return rule


def _count_broadcasts(hass: HomeAssistant) -> list[int]:
    sent: list[int] = []

    @callback
    def _on() -> None:
        sent.append(1)

    async_dispatcher_connect(hass, signal_for_rule("r1"), _on)
    return sent


@pytest.mark.parametrize("flag_to", ["on", "off"])
async def test_flag_change_during_grace_is_dormant(
    hass: HomeAssistant, freezer, flag_to
):
    light = FakeLight(hass)
    await _set(hass, "light.test", "on")  # non-compliant from the start
    await _set(hass, "input_boolean.home", "off" if flag_to == "on" else "on")
    await _setup_in_grace(hass, debounce_enabled=False, flags=_HOME_FLAG)
    sent = _count_broadcasts(hass)

    await _set(hass, "input_boolean.home", flag_to)
    assert _status(hass) == STATUS_STARTING
    assert light.count() == 0
    assert sent  # card flag rows refreshed although the status stayed STARTING

    await _tick(hass, freezer, GRACE)  # grace-end sweep checks everything once
    if flag_to == "on":
        assert light.count() == 1
    else:
        assert light.count() == 0
        assert _status(hass) == STATUS_CONDITIONAL


async def test_flag_and_target_entity_dormant_during_grace(
    hass: HomeAssistant, freezer
):
    """An entity that is both flag and target: no enforce in grace, enforced at
    grace end."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "off")
    await _set(hass, "input_boolean.home", "on")
    await _setup_in_grace(
        hass,
        debounce_enabled=False,
        flags=[{"entity": "light.test", "match_state": "on"}],
    )
    await _set(hass, "light.test", "on")
    assert _status(hass) == STATUS_STARTING
    assert light.count() == 0

    await _tick(hass, freezer, GRACE)
    assert light.count() == 1


async def test_flag_change_after_grace_unchanged(hass: HomeAssistant, freezer):
    """Post-grace: a flag becoming satisfied still re-derives and sweeps."""
    light = FakeLight(hass)
    await _set(hass, "light.test", "on")
    await _set(hass, "input_boolean.home", "off")
    await _setup(hass, freezer, debounce_enabled=False, flags=_HOME_FLAG)
    assert _status(hass) == STATUS_CONDITIONAL
    assert light.count() == 0
    await _set(hass, "input_boolean.home", "on")
    assert light.count() == 1
    assert _status(hass) == STATUS_ARMED
