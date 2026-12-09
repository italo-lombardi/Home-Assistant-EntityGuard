"""0.6.0 follow-up, sweeps-status pack.

NEW-1: the condition-change sweep fires the same skips as every other sweep
       (skip fires on every sweep; not edge-triggered).
m2:    control actions inside startup grace keep status `starting`.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.entity_guard.const import (
    ERROR_THRESHOLD,
    EVENT_SKIPPED,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
    STARTUP_GRACE_PERIOD_SECONDS,
    STATUS_ARMED,
    STATUS_ERROR,
    STATUS_STARTING,
)
from custom_components.entity_guard.models import Flag
from custom_components.entity_guard.rule_engine import (
    RuleEngine,
    signal_master_update,
)
from custom_components.entity_guard.storage import EntityGuardStore

from .test_attr_off_target import CELLS, SRC, TRIGGERING
from .test_rule_engine_follow import _make_config, _make_engine

COND = "input_boolean.home"


@pytest.fixture
async def engines():
    """Engines to unload at teardown, also when an assert failed (no lingering
    timers leak into the next test)."""
    made: list[RuleEngine] = []
    yield made
    for engine in made:
        await engine.async_unload()


async def _settle(hass):
    await hass.async_block_till_done()
    await asyncio.sleep(0.01)
    await hass.async_block_till_done()


async def _flag_rule(hass, engines, mode, cell, target_state, target_attrs):
    """Real listener rule gated on COND (initially unmet)."""
    target, attr, sdom, svc, (op, thr, val), src = CELLS[cell]
    fixed = mode == MODE_FIXED_ATTRIBUTE
    config = _make_config(
        mode=mode,
        target_entities=[target],
        attribute=attr,
        operator=op if fixed else None,
        threshold=thr if fixed else None,
        target_value=val if fixed else None,
        source_entity=SRC,
        flags=[Flag(entity=COND, match_state="on")],
    )
    engine = _make_engine(hass, config)
    engines.append(engine)
    skipped, service = [], AsyncMock()
    hass.bus.async_listen(
        EVENT_SKIPPED, callback(lambda e: skipped.append(e.data["reason"]))
    )
    hass.services.async_register(sdom, svc, service)
    hass.states.async_set(SRC, src)
    hass.states.async_set(COND, "off")
    hass.states.async_set(target, target_state, target_attrs)
    await engine.async_setup()
    await _end_grace(hass)
    await _settle(hass)
    return engine, service, skipped


@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
@pytest.mark.parametrize(
    ("cell", "reason"), [("light", "light_off"), ("fan", "target_off")]
)
async def test_condition_met_sweep_fires_off_skip(
    hass: HomeAssistant, engines, mode, cell, reason
):
    """NEW-1: condition flips to met while the target is off → the sweep fires
    the off skip (as the source/re-enable/grace-end sweeps do), sends nothing."""
    attr = CELLS[cell][1]
    engine, service, skipped = await _flag_rule(
        hass, engines, mode, cell, "off", {attr: TRIGGERING[cell]}
    )
    assert skipped == []

    hass.states.async_set(COND, "on")
    await _settle(hass)

    assert skipped == [reason]
    assert engine._state.skip_count_today == 1
    service.assert_not_awaited()


async def test_condition_met_sweep_fires_light_unavailable(
    hass: HomeAssistant, engines
):
    """NEW-1: fixed colour rule, bulb unavailable → light_unavailable on the
    condition sweep."""
    config = _make_config(
        mode=MODE_FIXED_ATTRIBUTE,
        target_entities=["light.l"],
        attribute="color_temp_kelvin",
        target_value=2700,
        flags=[Flag(entity=COND, match_state="on")],
    )
    engine = _make_engine(hass, config)
    engines.append(engine)
    skipped = []
    hass.bus.async_listen(
        EVENT_SKIPPED, callback(lambda e: skipped.append(e.data["reason"]))
    )
    hass.states.async_set(COND, "off")
    hass.states.async_set("light.l", "unavailable")
    await engine.async_setup()
    await _end_grace(hass)
    await _settle(hass)

    hass.states.async_set(COND, "on")
    await _settle(hass)

    assert skipped == ["light_unavailable"]


@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_condition_met_sweep_still_enforces_on_target_once(
    hass: HomeAssistant, engines, mode
):
    """Control: an on, non-compliant target is enforced exactly once, no skip."""
    _engine, service, skipped = await _flag_rule(
        hass, engines, mode, "light", "on", {"brightness": TRIGGERING["light"]}
    )
    hass.states.async_set(COND, "on")
    await _settle(hass)

    service.assert_awaited_once()
    assert skipped == []


async def test_condition_met_sweep_ignores_missing_target(hass: HomeAssistant, engines):
    """A target not in the state machine is passed over (no skip, no write);
    the present off light still fires its skip."""
    config = _make_config(
        mode=MODE_FIXED_ATTRIBUTE,
        target_entities=["light.gone", "light.t"],
        attribute="brightness",
        operator="gt",
        threshold=100,
        target_value=100,
        flags=[Flag(entity=COND, match_state="on")],
    )
    engine = _make_engine(hass, config)
    engines.append(engine)
    skipped, service = [], AsyncMock()
    hass.bus.async_listen(
        EVENT_SKIPPED, callback(lambda e: skipped.append(e.data["entity_id"]))
    )
    hass.services.async_register("light", "turn_on", service)
    hass.states.async_set(COND, "off")
    hass.states.async_set("light.t", "off", {"brightness": 200})
    await engine.async_setup()
    await _end_grace(hass)
    await _settle(hass)

    hass.states.async_set(COND, "on")
    await _settle(hass)

    assert skipped == ["light.t"]
    service.assert_not_awaited()


# --- m2: startup grace stays `starting` -------------------------------------


async def _grace_engine(hass, engines, *, errors=0):
    """Real engine through async_setup, still inside startup grace."""
    config = _make_config(
        mode=MODE_FIXED_STATE,
        target_entities=["switch.t"],
        trigger_states=["on"],
        target_state="off",
    )
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {"consecutive_errors": errors}
    store.runtime_to_blob = EntityGuardStore.runtime_to_blob
    store.blob_to_runtime = EntityGuardStore.blob_to_runtime
    master = [True]
    engine = RuleEngine(hass, config, store, lambda: master[0])
    engines.append(engine)
    hass.services.async_register("switch", "turn_off", AsyncMock())
    hass.states.async_set("switch.t", "off")
    await engine.async_setup()
    await hass.async_block_till_done()
    assert engine.current_status() == STATUS_STARTING
    return engine, master


async def _end_grace(hass):
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=STARTUP_GRACE_PERIOD_SECONDS + 1)
    )
    await hass.async_block_till_done()


async def _unsuppress(hass, engine, master):
    await engine.async_unsuppress()


async def _clear_history(hass, engine, master):
    await engine.async_clear_history()


async def _switch_off_on(hass, engine, master):
    engine.set_enabled(False)
    engine.set_enabled(True)


async def _master_off_on(hass, engine, master):
    for on in (False, True):
        master[0] = on
        async_dispatcher_send(hass, signal_master_update())
        await hass.async_block_till_done()


async def _test_enforce(hass, engine, master):
    await engine.async_test_enforce()


@pytest.mark.parametrize(
    "action",
    [_unsuppress, _clear_history, _switch_off_on, _master_off_on, _test_enforce],
)
async def test_control_action_in_grace_keeps_starting(
    hass: HomeAssistant, engines, action
):
    """m2: a control action inside grace leaves `starting` (README:311,
    BEHAVIOR:372); grace end then paints `armed`."""
    engine, master = await _grace_engine(hass, engines)
    await action(hass, engine, master)
    await hass.async_block_till_done()
    assert engine.current_status() == STATUS_STARTING

    await _end_grace(hass)
    assert engine.current_status() == STATUS_ARMED


async def test_persisted_error_in_grace_shows_starting_then_error(
    hass: HomeAssistant,
    engines,
):
    """m2: a persisted ERROR rule shows `starting` in grace (also after a control
    action), then `error` at grace end (BEHAVIOR:370)."""
    engine, _ = await _grace_engine(hass, engines, errors=ERROR_THRESHOLD)
    await engine.async_unsuppress()
    assert engine.current_status() == STATUS_STARTING

    await _end_grace(hass)
    assert engine.current_status() == STATUS_ERROR
