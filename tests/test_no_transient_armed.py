"""A flag or source sweep that leads to an enforce must not write a transient ARMED.

Prod 2026-12-10: every conditional→pending flip wrote "armed" ~1 ms before
"pending" (two logbook/recorder rows). The flag sweep derived ARMED first, and
the target eval task set PENDING right after.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.entity_guard.const import (
    MODE_DYNAMIC_STATE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
    OPERATOR_GT,
    SOURCE_VALUE_FROM_STATE,
    STATUS_ARMED,
    STATUS_CONDITIONAL,
    STATUS_DISABLED,
    STATUS_ENFORCING,
    STATUS_MASTER_DISABLED,
    STATUS_PENDING,
    STATUS_STARTING,
    STATUS_SUPPRESSED,
    STATUS_VERIFYING,
)
from custom_components.entity_guard.models import Flag, RuleConfig
from custom_components.entity_guard.rule_engine import RuleEngine, signal_for_rule
from custom_components.entity_guard.storage import EntityGuardStore

FLAG = "input_boolean.away"
TARGET = "light.office"
OTHER = "light.hall"


def _config(**overrides) -> RuleConfig:
    defaults = {
        "name": "Rule",
        "unique_id": "armed-uid",
        "target_entities": [TARGET],
        "mode": MODE_FIXED_STATE,
        "trigger_states": ["on"],
        "target_state": "off",
        "delay_seconds": 120,
        "attribute": None,
        "operator": None,
        "threshold": None,
        "target_value": None,
        "flags": [Flag(entity=FLAG, match_state="on")],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
    }
    defaults.update(overrides)
    return RuleConfig(**defaults)


def _engine(hass, config) -> RuleEngine:
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.runtime_to_blob = EntityGuardStore.runtime_to_blob
    store.blob_to_runtime = EntityGuardStore.blob_to_runtime
    engine = RuleEngine(hass, config, store, lambda: True)
    engine._startup_complete = True
    return engine


async def _statuses_after(hass, engine, entity_id, value) -> tuple[str, list[str]]:
    """Drive entity_id to value through async_evaluate; return broadcast statuses."""
    seen: list[str] = []

    @callback
    def _capture(*_args: object) -> None:
        seen.append(engine.current_status())

    unsub = async_dispatcher_connect(
        hass, signal_for_rule(engine._config.unique_id), _capture
    )
    try:
        hass.states.async_set(entity_id, value)
        await engine.async_evaluate(entity_id, hass.states.get(entity_id))
        await hass.async_block_till_done()
        status = engine.current_status()
    finally:
        unsub()
        await engine.async_unload()
    return status, seen


async def _prime_conditional(hass, engine) -> None:
    hass.states.async_set(FLAG, "off")
    await engine.async_evaluate(FLAG, hass.states.get(FLAG))
    assert engine.current_status() == STATUS_CONDITIONAL


async def test_flag_met_with_drifted_target_goes_straight_to_pending(
    hass: HomeAssistant,
):
    engine = _engine(hass, _config())
    hass.states.async_set(TARGET, "on")
    await _prime_conditional(hass, engine)

    status, seen = await _statuses_after(hass, engine, FLAG, "on")

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen
    assert seen[0] == STATUS_CONDITIONAL  # flag rows refreshed under old status


async def test_flag_met_with_compliant_target_still_arms(hass: HomeAssistant):
    """No enforce coming: the sweep itself must derive ARMED (unchanged path)."""
    engine = _engine(hass, _config(target_entities=[TARGET, OTHER]))
    hass.states.async_set(TARGET, "off")
    hass.states.async_set(OTHER, "off")
    await _prime_conditional(hass, engine)

    status, seen = await _statuses_after(hass, engine, FLAG, "on")

    assert status == STATUS_ARMED
    assert seen == [STATUS_ARMED]


async def test_flag_that_is_also_a_target_goes_straight_to_pending(
    hass: HomeAssistant,
):
    """Flag ∩ target: the fall-through eval sets PENDING, the sweep must not ARM."""
    engine = _engine(
        hass,
        _config(
            target_entities=[TARGET],
            flags=[Flag(entity=TARGET, match_state="on")],
        ),
    )
    hass.states.async_set(TARGET, "off")
    await engine.async_evaluate(TARGET, hass.states.get(TARGET))
    assert engine.current_status() == STATUS_CONDITIONAL

    status, seen = await _statuses_after(hass, engine, TARGET, "on")

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_dynamic_source_change_goes_straight_to_pending(hass: HomeAssistant):
    source = "binary_sensor.motion"
    engine = _engine(
        hass,
        _config(
            mode=MODE_DYNAMIC_STATE,
            trigger_states=[],
            flags=[],
            source_entity=source,
            follow_invert=False,
            source_value_from=SOURCE_VALUE_FROM_STATE,
            source_attribute=None,
        ),
    )
    hass.states.async_set(TARGET, "off")
    hass.states.async_set(source, "off")
    await engine.async_evaluate(source, hass.states.get(source))
    await hass.async_block_till_done()
    assert engine.current_status() == STATUS_ARMED
    engine._current_status = STATUS_CONDITIONAL  # any non-ARMED prior status

    status, seen = await _statuses_after(hass, engine, source, "on")

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_flag_met_with_no_delay_goes_straight_to_enforcing(hass: HomeAssistant):
    """Delay 0: the eval task enforces at once; prod saw armed → enforcing."""
    hass.services.async_register("light", "turn_off", lambda call: None)
    engine = _engine(hass, _config(delay_seconds=0))
    hass.states.async_set(TARGET, "on")
    await _prime_conditional(hass, engine)

    _status, seen = await _statuses_after(hass, engine, FLAG, "on")

    assert STATUS_ENFORCING in seen, seen
    assert STATUS_ARMED not in seen[: seen.index(STATUS_ENFORCING)], seen


async def test_mixed_flag_sweep_skip_sibling_first_goes_straight_to_pending(
    hass: HomeAssistant,
):
    """A skip target listed first must not derive ARMED before PENDING exists
    (eval tasks start eagerly in list order)."""
    engine = _engine(
        hass,
        _config(
            target_entities=[OTHER, TARGET],
            mode=MODE_FIXED_ATTRIBUTE,
            attribute="brightness",
            operator=OPERATOR_GT,
            threshold=100.0,
            target_value=50.0,
            trigger_states=[],
        ),
    )
    hass.states.async_set(OTHER, "off")  # light_off skip
    hass.states.async_set(TARGET, "on", {"brightness": 200})  # drifted
    await _prime_conditional(hass, engine)

    status, seen = await _statuses_after(hass, engine, FLAG, "on")

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_mixed_source_sweep_compliant_sibling_first_goes_straight_to_pending(
    hass: HomeAssistant,
):
    source = "binary_sensor.motion"
    engine = _engine(
        hass,
        _config(
            target_entities=[OTHER, TARGET],
            mode=MODE_DYNAMIC_STATE,
            trigger_states=[],
            flags=[],
            source_entity=source,
            follow_invert=False,
            source_value_from=SOURCE_VALUE_FROM_STATE,
            source_attribute=None,
        ),
    )
    hass.states.async_set(OTHER, "on")  # already follows source=on
    hass.states.async_set(TARGET, "off")  # drifted
    hass.states.async_set(source, "off")
    engine._current_status = STATUS_CONDITIONAL  # any non-ARMED prior status

    status, seen = await _statuses_after(hass, engine, source, "on")

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


# ---------------------------------------------------------------------------
# Re-arm sweeps: grace end, re-enable, master on, unsuppress, suppression
# expiry. Prod 2026-12-10 (beta4): starting → armed → pending 0.68 ms apart at
# grace end.
# ---------------------------------------------------------------------------


async def _rearm_statuses(hass, engine, rearm) -> tuple[str, list[str]]:
    seen: list[str] = []

    @callback
    def _capture(*_args: object) -> None:
        seen.append(engine.current_status())

    unsub = async_dispatcher_connect(
        hass, signal_for_rule(engine._config.unique_id), _capture
    )
    try:
        result = rearm()
        if result is not None:
            await result
        await hass.async_block_till_done()
        status = engine.current_status()
    finally:
        unsub()
        await engine.async_unload()
    return status, seen


def _rearm_engine(hass, targets=(TARGET,)) -> RuleEngine:
    engine = _engine(hass, _config(target_entities=list(targets), flags=[]))
    hass.states.async_set(TARGET, "on")  # drifted
    hass.states.async_set(OTHER, "off")  # compliant
    return engine


async def test_grace_end_goes_straight_to_pending(hass: HomeAssistant):
    engine = _rearm_engine(hass, targets=(OTHER, TARGET))
    engine._startup_complete = False
    engine._current_status = STATUS_STARTING

    status, seen = await _rearm_statuses(
        hass, engine, lambda: engine._handle_startup_grace_done(MagicMock())
    )

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_reenable_goes_straight_to_pending(hass: HomeAssistant):
    engine = _rearm_engine(hass)
    engine.set_enabled(False)
    assert engine.current_status() == STATUS_DISABLED

    status, seen = await _rearm_statuses(hass, engine, lambda: engine.set_enabled(True))

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_master_on_goes_straight_to_pending(hass: HomeAssistant):
    master = {"on": False}
    engine = _rearm_engine(hass)
    engine._master_enabled_getter = lambda: master["on"]
    engine._handle_master_changed()
    assert engine.current_status() == STATUS_MASTER_DISABLED
    master["on"] = True

    status, seen = await _rearm_statuses(hass, engine, engine._handle_master_changed)

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_unsuppress_goes_straight_to_pending(hass: HomeAssistant):
    engine = _rearm_engine(hass)
    await engine.async_suppress(10)
    assert engine.current_status() == STATUS_SUPPRESSED

    status, seen = await _rearm_statuses(hass, engine, engine.async_unsuppress)

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_suppression_expiry_goes_straight_to_pending(hass: HomeAssistant):
    engine = _rearm_engine(hass)
    await engine.async_suppress(10)
    assert engine.current_status() == STATUS_SUPPRESSED
    engine._suppression_timer_unsub()  # fire the expiry by hand below
    engine._state.suppressed_until = dt_util.now() - timedelta(seconds=1)

    status, seen = await _rearm_statuses(
        hass, engine, lambda: engine._handle_suppression_expired(MagicMock())
    )

    assert status == STATUS_PENDING
    assert STATUS_ARMED not in seen, seen


async def test_grace_end_with_nothing_to_enforce_still_arms(hass: HomeAssistant):
    """Control: no enforce coming, the grace-end derive must still run."""
    engine = _rearm_engine(hass, targets=(OTHER,))
    engine._startup_complete = False
    engine._current_status = STATUS_STARTING

    status, seen = await _rearm_statuses(
        hass, engine, lambda: engine._handle_startup_grace_done(MagicMock())
    )

    assert status == STATUS_ARMED
    assert seen[0] == STATUS_ARMED


async def _with_lock_held(hass, engine, action) -> str:
    """Run action while reentrance_lock is held (a verify corrective mid-call)."""
    lock = engine._state.reentrance_lock
    await lock.acquire()
    try:
        result = action()
        if result is not None:
            await result
        status = engine.current_status()
    finally:
        lock.release()
    await hass.async_block_till_done()
    await engine.async_unload()
    return status


def _delay0_engine(hass, **overrides) -> RuleEngine:
    hass.services.async_register("light", "turn_off", lambda call: None)
    engine = _engine(hass, _config(delay_seconds=0, **overrides))
    hass.states.async_set(TARGET, "on")
    return engine


async def test_reenable_while_lock_held_derives_at_once(hass: HomeAssistant):
    """A parked delay-0 enforce must not leave DISABLED on an enabled rule."""
    engine = _delay0_engine(hass, flags=[])
    engine.set_enabled(False)

    status = await _with_lock_held(hass, engine, lambda: engine.set_enabled(True))

    assert status == STATUS_ARMED


async def test_unsuppress_while_lock_held_derives_at_once(hass: HomeAssistant):
    engine = _delay0_engine(hass, flags=[])
    await engine.async_suppress(10)

    status = await _with_lock_held(hass, engine, engine.async_unsuppress)

    assert status == STATUS_ARMED


async def test_flag_met_while_lock_held_derives_at_once(hass: HomeAssistant):
    """Same for the flag sweep: no stale CONDITIONAL while the enforce parks."""
    engine = _delay0_engine(hass)
    await _prime_conditional(hass, engine)
    hass.states.async_set(FLAG, "on")

    status = await _with_lock_held(
        hass, engine, lambda: engine.async_evaluate(FLAG, hass.states.get(FLAG))
    )

    assert status == STATUS_ARMED


# ---------------------------------------------------------------------------
# Delayed enforce: no stale PENDING between ENFORCING and the post-send status.
# Prod 2026-12-11 (beta4): enforcing → pending → verifying 0.7 ms apart.
# ---------------------------------------------------------------------------


async def _fire_delayed(hass, engine, targets_on) -> list[str]:
    """Arm countdowns for targets_on, fire TARGET's, return broadcast statuses."""
    hass.services.async_register("light", "turn_off", lambda call: None)
    for t in targets_on:
        hass.states.async_set(t, "on")
        await engine.async_evaluate(t, hass.states.get(t))
    assert engine.current_status() == STATUS_PENDING
    seen: list[str] = []

    @callback
    def _capture(*_args: object) -> None:
        seen.append(engine.current_status())

    unsub = async_dispatcher_connect(
        hass, signal_for_rule(engine._config.unique_id), _capture
    )
    try:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=121))
        await hass.async_block_till_done()
    finally:
        unsub()
    return seen


async def test_delayed_enforce_goes_enforcing_to_verifying(hass: HomeAssistant):
    engine = _engine(hass, _config(flags=[], verify_enabled=True))

    seen = await _fire_delayed(hass, engine, [TARGET])
    await engine.async_unload()

    assert STATUS_ENFORCING in seen, seen
    after = seen[seen.index(STATUS_ENFORCING) :]
    assert STATUS_PENDING not in after, seen
    assert STATUS_VERIFYING in after, seen


async def test_delayed_enforce_without_verify_goes_enforcing_to_armed(
    hass: HomeAssistant,
):
    engine = _engine(hass, _config(flags=[]))

    seen = await _fire_delayed(hass, engine, [TARGET])
    await engine.async_unload()

    after = seen[seen.index(STATUS_ENFORCING) :]
    assert STATUS_PENDING not in after, seen
    assert engine.current_status() == STATUS_ARMED
    assert engine.pending_enforcement_due() == {}


async def test_delayed_enforce_keeps_sibling_countdown(hass: HomeAssistant, freezer):
    """A sibling still counting down keeps the rule PENDING after the send."""
    hass.services.async_register("light", "turn_off", lambda call: None)
    engine = _engine(hass, _config(flags=[], target_entities=[TARGET, OTHER]))
    hass.states.async_set(OTHER, "off")
    hass.states.async_set(TARGET, "on")
    await engine.async_evaluate(TARGET, hass.states.get(TARGET))
    freezer.tick(timedelta(seconds=60))
    hass.states.async_set(OTHER, "on")  # OTHER's countdown starts 60 s later
    await engine.async_evaluate(OTHER, hass.states.get(OTHER))

    freezer.tick(timedelta(seconds=61))  # TARGET due, OTHER not yet
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    status = engine.current_status()
    due = engine.pending_enforcement_due()
    await engine.async_unload()

    assert status == STATUS_PENDING
    assert list(due) == [OTHER]


async def test_reenable_with_cooldown_sibling_first_goes_straight_to_pending(
    hass: HomeAssistant,
):
    """A drifted target held by its cooldown must not be scheduled first: its
    eval derives COOLDOWN before the enforcing sibling's PENDING exists."""
    engine = _engine(
        hass,
        _config(flags=[], target_entities=[OTHER, TARGET], debounce_enabled=True),
    )
    hass.states.async_set(OTHER, "on")
    hass.states.async_set(TARGET, "on")
    engine.set_enabled(False)
    engine._state.cooldowns[OTHER] = dt_util.now() + timedelta(seconds=600)

    status, seen = await _rearm_statuses(hass, engine, lambda: engine.set_enabled(True))

    assert status == STATUS_PENDING
    assert seen == [STATUS_PENDING] * len(seen), seen


async def test_sibling_countdowns_firing_together_never_show_armed(
    hass: HomeAssistant, freezer
):
    """Two countdowns fire in one tick; the second waits on the lock behind the
    first's slow call. Between the two sends the rule must stay ENFORCING."""
    release = asyncio.Event()

    async def _slow_turn_off(call):
        await release.wait()

    hass.services.async_register("light", "turn_off", _slow_turn_off)
    engine = _engine(hass, _config(flags=[], target_entities=[TARGET, OTHER]))
    for t in (TARGET, OTHER):
        hass.states.async_set(t, "on")
        await engine.async_evaluate(t, hass.states.get(t))
    seen: list[tuple[str, list[str]]] = []

    @callback
    def _capture(*_args: object) -> None:
        seen.append((engine.current_status(), list(engine.pending_enforcement_due())))

    unsub = async_dispatcher_connect(
        hass, signal_for_rule(engine._config.unique_id), _capture
    )
    try:
        freezer.tick(timedelta(seconds=121))
        async_fire_time_changed(hass)
        for _ in range(20):  # let both timers run up to the slow call
            await asyncio.sleep(0)
        mid = engine.current_status()
        due_mid = engine.pending_enforcement_due()
        release.set()
        await hass.async_block_till_done()
    finally:
        unsub()
        release.set()
        await engine.async_unload()

    assert mid == STATUS_ENFORCING
    assert due_mid == {}
    statuses = [s for s, _due in seen]
    last_enforcing = len(statuses) - 1 - statuses[::-1].index(STATUS_ENFORCING)
    assert STATUS_ARMED not in statuses[:last_enforcing], seen
    assert STATUS_PENDING not in statuses, seen
    assert statuses[-1] == STATUS_ARMED, seen
