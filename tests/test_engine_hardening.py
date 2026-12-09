"""Engine-hardening regressions (F-030 ... G-205), driven through real config
entries, real services and real state listeners."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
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
    EVENT_ENFORCED,
    EVENT_LOOP_DETECTED,
    EVENT_SKIPPED,
    STATUS_DISABLED,
    STATUS_ENFORCING,
    STATUS_MASTER_DISABLED,
    STATUS_SUPPRESSED,
)

TARGETS = ["light.a", "light.b", "light.c", "light.d"]


@pytest.fixture(autouse=True)
def _no_card_install():
    # The card install needs hass.http (absent in the test harness); it is not
    # under test here.
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        yield


def _rule_data(**overrides):
    data = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": "hardening-rule",
        "rule_name": "Hardening Rule",
        "target_entities": list(TARGETS),
        "mode": "fixed_state",
        "trigger_states": ["on"],
        "target_state": "off",
        "delay_seconds": 0,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": False,
    }
    data.update(overrides)
    return data


async def _setup(hass: HomeAssistant, *, hub_options=None, **overrides):
    """Set up hub + one rule entry for real; returns (hub, rule, engine)."""
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB},
        options=hub_options or {},
        title="Entity Guard Hub",
    )
    data = _rule_data(**overrides)
    rule = MockConfigEntry(
        domain=DOMAIN, data=data, title=data["rule_name"], unique_id=data["rule_id"]
    )
    hub.add_to_hass(hass)
    rule.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()
    return hub, rule, hass.data[DOMAIN]["engines"][rule.entry_id]


def _end_grace(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))


def _slow_service(hass: HomeAssistant, domain: str, service: str):
    """Register a blocking service whose FIRST call parks until released."""
    calls: list[str] = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _handler(call):
        eid = call.data["entity_id"]
        calls.append(eid if isinstance(eid, str) else eid[0])
        entered.set()
        await release.wait()

    hass.services.async_register(domain, service, _handler)
    return calls, entered, release


def _listen(hass: HomeAssistant, event_type: str) -> list:
    seen: list = []

    @callback
    def _cb(event):
        seen.append(event)

    hass.bus.async_listen(event_type, _cb)
    return seen


# ---------------------------------------------------------------------------
# F-030: gates re-checked after acquiring reentrance_lock
# ---------------------------------------------------------------------------


async def _queue_four_then(hass: HomeAssistant, action, **overrides):
    """Park target 1 in a slow call with targets 2-4 queued on the lock, run
    `action` (the user's stop), release, and return (calls, engine, enforced)."""
    for eid in TARGETS:
        hass.states.async_set(eid, "on")
    _hub, rule, engine = await _setup(hass, **overrides)
    calls, entered, release = _slow_service(hass, "light", "turn_off")
    enforced = _listen(hass, EVENT_ENFORCED)
    _end_grace(hass)
    await asyncio.wait_for(entered.wait(), 5)
    assert calls == ["light.a"]
    await action(hass, rule, engine)
    release.set()
    await hass.async_block_till_done()
    return calls, engine, enforced


async def _disable_rule(hass, _rule, _engine):
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.hardening_rule_enabled"}, True
    )


async def _master_off(hass, _rule, _engine):
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.entity_guard_hub_master_enabled"},
        True,
    )


async def _panic(hass, _rule, _engine):
    await hass.services.async_call(DOMAIN, "panic_stop", {}, True)


async def _suppress(hass, _rule, engine):
    await hass.services.async_call(
        DOMAIN,
        "suppress",
        {"rule_id": engine.config.unique_id, "duration_minutes": 10},
        True,
    )


async def test_queued_enforces_stop_after_disable(hass: HomeAssistant):
    calls, engine, enforced = await _queue_four_then(hass, _disable_rule)
    assert calls == ["light.a"], "queued targets were commanded after disable"
    assert len(enforced) == 1
    assert engine.current_status() == STATUS_DISABLED
    assert len(engine.state.rate_limit_window) == 1
    assert engine._pending_enforcement_due == {}


async def test_queued_enforces_stop_after_master_off(hass: HomeAssistant):
    calls, engine, _ = await _queue_four_then(hass, _master_off)
    assert calls == ["light.a"], "queued targets were commanded after master off"
    assert engine.current_status() == STATUS_MASTER_DISABLED


async def test_queued_enforces_stop_after_panic_stop(hass: HomeAssistant):
    calls, engine, _ = await _queue_four_then(hass, _panic)
    assert calls == ["light.a"], "queued targets were commanded after panic_stop"
    assert engine.current_status() != STATUS_ENFORCING


async def test_queued_enforces_stop_after_suppress(hass: HomeAssistant):
    calls, engine, _ = await _queue_four_then(hass, _suppress)
    assert calls == ["light.a"], "queued targets were commanded while suppressed"
    assert engine.current_status() == STATUS_SUPPRESSED
    assert len(engine.state.rate_limit_window) == 1


async def test_queued_delayed_enforces_leave_no_pending_due(hass: HomeAssistant):
    """Delayed path: four delayed _fire tasks reach _enforce; three queue on the
    lock. After disable they return without a command, status != ENFORCING, the
    rate window holds only the one real enforce and no due entry lingers."""

    for eid in TARGETS:
        hass.states.async_set(eid, "on")
    _hub, _rule, engine = await _setup(hass, delay_seconds=1)
    calls, entered, release = _slow_service(hass, "light", "turn_off")
    _end_grace(hass)
    await asyncio.sleep(0)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=63))
    await asyncio.wait_for(entered.wait(), 5)
    await _disable_rule(hass, None, engine)
    release.set()
    await hass.async_block_till_done()
    assert calls == ["light.a"]
    assert engine.current_status() == STATUS_DISABLED
    assert len(engine.state.rate_limit_window) == 1
    assert engine._pending_enforcement_due == {}


async def test_loop_detected_fires_once_for_queued_targets(hass: HomeAssistant):
    """Limit 1: target 1 enforces, target 2 trips loop protection, targets 3-4
    must see the suppression and return — one loop_detected, not three."""
    for eid in TARGETS:
        hass.states.async_set(eid, "on")
    _hub, _rule, engine = await _setup(hass, max_enforcements_per_minute=1)
    calls: list[str] = []

    async def _handler(call):
        calls.append(call.data["entity_id"])
        await asyncio.sleep(0)

    hass.services.async_register("light", "turn_off", _handler)
    loops = _listen(hass, EVENT_LOOP_DETECTED)
    _end_grace(hass)
    await hass.async_block_till_done()
    assert len(loops) == 1, f"loop_detected fired {len(loops)}x"
    assert len(calls) == 1
    assert engine.current_status() == STATUS_SUPPRESSED


async def test_forced_cycle_corrective_runs_while_suppressed(hass: HomeAssistant):
    """A forced verify cycle's corrective bypasses suppression (BEHAVIOR §4/§5);
    the F-030 lock-top re-check must not block it."""
    hass.states.async_set("light.a", "off")
    _hub, rule, engine = await _setup(
        hass, target_entities=["light.a"], verify_enabled=True
    )
    calls: list[str] = []

    async def _ignore(call):  # silent-ignore device: never moves
        calls.append(call.data["entity_id"])

    hass.services.async_register("light", "turn_off", _ignore)
    _end_grace(hass)
    await hass.async_block_till_done()
    await _suppress(hass, None, engine)
    # Drift while suppressed: no automatic cycle starts.
    hass.states.async_set("light.a", "on")
    await hass.async_block_till_done()
    assert calls == []
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.hardening_rule_test_enforce"}, True
    )
    await hass.async_block_till_done()
    assert calls == ["light.a"]
    assert "light.a" in engine._forced_verifications
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=70))
    await hass.async_block_till_done()
    assert calls == ["light.a", "light.a"], "forced-cycle corrective was blocked"
    await hass.config_entries.async_unload(rule.entry_id)
    await hass.async_block_till_done()


async def test_queued_enforce_skips_when_flags_lapse(hass: HomeAssistant):
    """A flag going unmet while a target waits on the lock blocks its command."""
    for eid in TARGETS:
        hass.states.async_set(eid, "on")
    hass.states.async_set("input_boolean.guard", "on")
    _hub, _rule, _engine = await _setup(
        hass, flags=[{"entity": "input_boolean.guard", "match_state": "on"}]
    )
    calls, entered, release = _slow_service(hass, "light", "turn_off")
    _end_grace(hass)
    await asyncio.wait_for(entered.wait(), 5)
    hass.states.async_set("input_boolean.guard", "off")
    release.set()
    await hass.async_block_till_done()
    assert calls == ["light.a"], "queued targets were commanded with flags unmet"


async def test_queued_enforce_silent_after_unload(hass: HomeAssistant):
    """Entry unload while delayed-enforce tasks queue on the lock (they are not
    tracked in _pending_eval_tasks, so unload cannot cancel them): no command."""
    for eid in TARGETS:
        hass.states.async_set(eid, "on")
    _hub, rule, _engine = await _setup(hass, delay_seconds=1)
    calls, entered, release = _slow_service(hass, "light", "turn_off")
    _end_grace(hass)
    await asyncio.sleep(0)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=63))
    await asyncio.wait_for(entered.wait(), 5)
    unload = hass.async_create_task(hass.config_entries.async_unload(rule.entry_id))
    await asyncio.sleep(0)
    release.set()
    await unload
    await hass.async_block_till_done()
    assert calls == ["light.a"], "queued targets were commanded after unload"


# ---------------------------------------------------------------------------
# F-031: identity-safe done-callback for _pending_eval_tasks
# ---------------------------------------------------------------------------


async def test_cancelled_eval_task_does_not_untrack_replacement(hass: HomeAssistant):
    hass.states.async_set("light.a", "on")
    _hub, _rule, engine = await _setup(hass, target_entities=["light.a"])
    calls: list[str] = []
    first_in = asyncio.Event()
    release_first = asyncio.Event()
    second_in = asyncio.Event()
    release_second = asyncio.Event()

    async def _handler(call):
        calls.append(call.data["entity_id"])
        if len(calls) == 1:
            first_in.set()
            await release_first.wait()
        else:
            second_in.set()
            await release_second.wait()

    hass.services.async_register("light", "turn_off", _handler)
    _end_grace(hass)
    await asyncio.wait_for(first_in.wait(), 5)
    task_a = engine._pending_eval_tasks["light.a"]
    # A new event on the same target cancels-and-replaces A (A keeps running in
    # its shielded call); the replacement C queues on the lock.
    hass.states.async_set("light.a", "on", {"brightness": 10})
    await asyncio.sleep(0)
    task_c = engine._pending_eval_tasks["light.a"]
    assert task_c is not task_a
    release_first.set()
    await asyncio.wait_for(second_in.wait(), 5)
    assert task_a.done()
    assert engine._pending_eval_tasks.get("light.a") is task_c, (
        "A's done-callback untracked the live replacement task"
    )
    release_second.set()
    await hass.async_block_till_done()
    assert "light.a" not in engine._pending_eval_tasks


# ---------------------------------------------------------------------------
# F-032: an enforce shielded across async_unload must not re-arm or re-persist
# ---------------------------------------------------------------------------


async def test_enforce_tail_after_unload_arms_nothing_and_persists_nothing(
    hass: HomeAssistant,
):
    hass.states.async_set("light.a", "on")
    _hub, rule, engine = await _setup(
        hass,
        target_entities=["light.a"],
        debounce_enabled=True,
        verify_enabled=True,
    )
    store = hass.data[DOMAIN]["storage"]
    uid = engine.config.unique_id
    calls, entered, release = _slow_service(hass, "light", "turn_off")
    tail_ran = asyncio.Event()
    hass.bus.async_listen(EVENT_ENFORCED, callback(lambda _e: tail_ran.set()))
    _end_grace(hass)
    await asyncio.wait_for(entered.wait(), 5)
    unload = hass.async_create_task(hass.config_entries.async_unload(rule.entry_id))
    await asyncio.sleep(0.01)
    assert unload.done()
    # The rule's blob is gone after unload (what F-052's removal does).
    store.delete_rule_state(uid)
    release.set()
    # The cancelled-but-shielded task is no longer awaited by
    # async_block_till_done; wait for its tail explicitly (EVENT_ENFORCED fires
    # in it), then let the post-lock tail finish.
    await asyncio.wait_for(tail_ran.wait(), 5)
    await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert calls == ["light.a"]
    assert engine.state.enforcement_count_total == 1
    assert uid not in store._data["rules"], "shielded tail re-persisted the blob"
    assert engine._recently_enforced_unsub is None
    assert engine._cooldown_broadcast_unsubs == {}
    assert engine._pending_verifications == {}


async def test_enforce_failure_after_unload_persists_nothing(hass: HomeAssistant):
    # F-032 sibling: the shielded call RAISES after async_unload + blob removal.
    # The failure tail (_fire_skipped + _record_failure) must not re-persist and
    # resurrect the deleted rule blob.
    hass.states.async_set("light.a", "on")
    _hub, rule, engine = await _setup(hass, target_entities=["light.a"])
    store = hass.data[DOMAIN]["storage"]
    uid = engine.config.unique_id
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _handler(call):
        entered.set()
        await release.wait()
        raise RuntimeError("device offline")

    hass.services.async_register("light", "turn_off", _handler)
    skipped = asyncio.Event()
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda _e: skipped.set()))
    _end_grace(hass)
    await asyncio.wait_for(entered.wait(), 5)
    unload = hass.async_create_task(hass.config_entries.async_unload(rule.entry_id))
    await asyncio.sleep(0.01)
    assert unload.done()
    store.delete_rule_state(uid)
    # CPython 3.14.7 quirk (silent on 3.12 and 3.14.9+; CI's setup-python "3.14"
    # gets the latest patch): asyncio.shield reports an exception from a shielded
    # future whose outer was cancelled to the loop handler (harness turns that
    # into a test error) even though the re-shield retrieves it. Not an EG bug.
    # Filter only that message.
    loop = asyncio.get_running_loop()
    orig_handler = loop.get_exception_handler()

    def _handler_filter(lp, ctx):
        if "exception in shielded future" not in ctx.get("message", ""):
            orig_handler(lp, ctx)

    loop.set_exception_handler(_handler_filter)
    try:
        release.set()
        await asyncio.wait_for(skipped.wait(), 5)
        await asyncio.sleep(0)
        await hass.async_block_till_done()
    finally:
        loop.set_exception_handler(orig_handler)
    assert engine.state.consecutive_errors == 1  # the failure tail did run
    assert uid not in store._data["rules"], "failure tail re-persisted the blob"


# ---------------------------------------------------------------------------
# F-037: a Force press does not consume the rate-limit budget
# ---------------------------------------------------------------------------


async def test_force_press_does_not_fill_rate_limit_window(hass: HomeAssistant):
    for eid in TARGETS:
        hass.states.async_set(eid, "off")
    _hub, _rule, engine = await _setup(hass, max_enforcements_per_minute=4)
    calls: list[str] = []

    async def _handler(call):
        calls.append(call.data["entity_id"])

    hass.services.async_register("light", "turn_off", _handler)
    loops = _listen(hass, EVENT_LOOP_DETECTED)
    _end_grace(hass)
    await hass.async_block_till_done()
    total_before = engine.state.enforcement_count_total
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.hardening_rule_test_enforce"}, True
    )
    await hass.async_block_till_done()
    assert len(calls) == 4
    assert engine.state.enforcement_count_total == total_before + 4  # still counted
    assert engine.state.rate_limit_window == []
    # A real drift right after the Force must enforce, not trip loop_detected.
    hass.states.async_set("light.a", "on")
    await hass.async_block_till_done()
    assert loops == []
    assert calls[-1] == "light.a" and len(calls) == 5


# ---------------------------------------------------------------------------
# F-038: clear_history on an ERROR rule never paints `starting`
# ---------------------------------------------------------------------------


async def test_clear_history_on_error_rule_never_writes_starting(hass: HomeAssistant):
    for eid in TARGETS[:3]:
        hass.states.async_set(eid, "off")
    _hub, _rule, engine = await _setup(hass, target_entities=TARGETS[:3])

    async def _broken(call):
        raise RuntimeError("device offline")

    hass.services.async_register("light", "turn_off", _broken)
    _end_grace(hass)
    await hass.async_block_till_done()
    for eid in TARGETS[:3]:
        hass.states.async_set(eid, "on")
        await hass.async_block_till_done()
    assert hass.states.get("sensor.hardening_rule_status").state == "error"

    painted: list[str] = []

    @callback
    def _on_change(event):
        if event.data["entity_id"] == "sensor.hardening_rule_status":
            painted.append(event.data["new_state"].state)

    hass.bus.async_listen("state_changed", _on_change)
    await hass.services.async_call(
        DOMAIN, "clear_history", {"rule_id": engine.config.unique_id}, True
    )
    await hass.async_block_till_done()
    assert "starting" not in painted, painted
    assert painted[-1] == "armed"
    assert hass.states.get("sensor.hardening_rule_enforcements_total").state == "0"


async def test_clear_history_on_armed_rule_still_refreshes_counters(
    hass: HomeAssistant,
):
    """Status unchanged (armed → armed): the dedupe broadcast still repaints."""
    hass.states.async_set("light.a", "off")
    _hub, _rule, engine = await _setup(hass, target_entities=["light.a"])
    hass.services.async_register("light", "turn_off", lambda call: None)
    _end_grace(hass)
    await hass.async_block_till_done()
    hass.states.async_set("light.a", "on")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hardening_rule_enforcements_total").state == "1"
    assert engine.current_status() == "armed"
    await hass.services.async_call(
        DOMAIN, "clear_history", {"rule_id": engine.config.unique_id}, True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hardening_rule_enforcements_total").state == "0"
    assert hass.states.get("binary_sensor.hardening_rule_recently_enforced").state == (
        "off"
    )


# ---------------------------------------------------------------------------
# F-039: non-finite color values do not escape the normalizers
# ---------------------------------------------------------------------------


async def test_infinite_kelvin_reading_skips_cleanly(hass: HomeAssistant):
    hass.states.async_set("light.a", "off")
    _hub, _rule, _engine = await _setup(
        hass,
        target_entities=["light.a"],
        mode="fixed_attribute",
        attribute="color_temp_kelvin",
        target_value=2700,
        trigger_states=[],
        target_state=None,
    )
    _end_grace(hass)
    await hass.async_block_till_done()
    skipped = _listen(hass, EVENT_SKIPPED)
    hass.states.async_set("light.a", "on", {"color_temp_kelvin": float("inf")})
    await hass.async_block_till_done()
    assert [e.data["reason"] for e in skipped] == ["attribute_unavailable"]


def test_infinite_rgb_channel_normalizes_to_none():
    from custom_components.entity_guard.rule_engine import _normalize_rgb_color

    assert _normalize_rgb_color([float("inf"), 0, 0]) is None


# ---------------------------------------------------------------------------
# F-044: a recreated hub keeps the previous master state
# ---------------------------------------------------------------------------


def _hub_entries(hass: HomeAssistant):
    return [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB
    ]


@pytest.mark.parametrize("stop", [_master_off, _panic])
async def test_recreated_hub_keeps_master_off(hass: HomeAssistant, stop):
    hass.states.async_set("light.a", "off")
    hub, rule, engine = await _setup(hass, target_entities=["light.a"])
    calls: list[str] = []
    hass.services.async_register(
        "light", "turn_off", lambda call: calls.append(call.data["entity_id"])
    )
    _end_grace(hass)
    await hass.async_block_till_done()
    await stop(hass, rule, engine)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_remove(hub.entry_id)
    await hass.async_block_till_done()
    hubs = _hub_entries(hass)
    assert len(hubs) == 1 and hubs[0].entry_id != hub.entry_id
    assert hubs[0].options.get("master_enabled") is False
    assert hass.data[DOMAIN]["hub_master_enabled"] is False
    (master,) = [
        s
        for s in hass.states.async_all("switch")
        if s.entity_id.startswith("switch.entity_guard_hub_master_enabled")
    ]
    assert master.state == "off"
    hass.states.async_set("light.a", "on")
    await hass.async_block_till_done()
    assert calls == [], "recreated hub turned master ON and enforced"
    assert engine.current_status() == STATUS_MASTER_DISABLED


async def test_recreated_hub_keeps_master_on(hass: HomeAssistant):
    hub, _rule, _engine = await _setup(hass, target_entities=["light.a"])
    assert await hass.config_entries.async_remove(hub.entry_id)
    await hass.async_block_till_done()
    assert _hub_entries(hass)[0].options.get("master_enabled") is True


# ---------------------------------------------------------------------------
# F-049 / G-205: missing-entity repair follows registry renames, incl. source
# ---------------------------------------------------------------------------


def _missing_issue(hass: HomeAssistant, rule):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"{rule.entry_id}_missing_targets"
    )


async def test_target_repair_clears_on_rename_back(hass: HomeAssistant):
    reg = er.async_get(hass)
    reg.async_get_or_create("light", "test", "a", suggested_object_id="a")
    _hub, rule, _engine = await _setup(hass, target_entities=["light.a"])
    assert _missing_issue(hass, rule) is None
    reg.async_update_entity("light.a", new_entity_id="light.a_renamed")
    await hass.async_block_till_done()
    assert _missing_issue(hass, rule) is not None
    reg.async_update_entity("light.a_renamed", new_entity_id="light.a")
    await hass.async_block_till_done()
    assert _missing_issue(hass, rule) is None, "repair stuck after rename back"


async def test_dynamic_source_rename_raises_and_clears_repair(hass: HomeAssistant):
    reg = er.async_get(hass)
    reg.async_get_or_create("light", "test", "a", suggested_object_id="a")
    reg.async_get_or_create(
        "binary_sensor", "test", "motion", suggested_object_id="motion"
    )
    _hub, rule, _engine = await _setup(
        hass,
        target_entities=["light.a"],
        mode="dynamic_state",
        source_entity="binary_sensor.motion",
        trigger_states=[],
        target_state=None,
    )
    assert _missing_issue(hass, rule) is None
    reg.async_update_entity(
        "binary_sensor.motion", new_entity_id="binary_sensor.hall_motion"
    )
    await hass.async_block_till_done()
    issue = _missing_issue(hass, rule)
    assert issue is not None, "renamed follow source raised no repair"
    assert issue.translation_placeholders["missing_entities"] == (
        "binary_sensor.motion"
    )
    reg.async_update_entity(
        "binary_sensor.hall_motion", new_entity_id="binary_sensor.motion"
    )
    await hass.async_block_till_done()
    assert _missing_issue(hass, rule) is None


async def test_fixed_rule_ignores_stale_source_entity(hass: HomeAssistant):
    """A fixed-mode rule carrying a leftover source_entity raises no repair."""
    hass.states.async_set("light.a", "off")
    _hub, rule, _engine = await _setup(
        hass, target_entities=["light.a"], source_entity="binary_sensor.gone"
    )
    assert _missing_issue(hass, rule) is None


# ---------------------------------------------------------------------------
# F-052: removing a rule deletes its persisted blob
# ---------------------------------------------------------------------------


async def test_removed_rule_blob_is_deleted(hass: HomeAssistant):
    hass.states.async_set("light.a", "off")
    _hub, rule, engine = await _setup(hass, target_entities=["light.a"])
    store = hass.data[DOMAIN]["storage"]
    uid = engine.config.unique_id
    assert uid in store._data["rules"]
    assert await hass.config_entries.async_remove(rule.entry_id)
    await hass.async_block_till_done()
    assert uid not in store._data["rules"], "orphan blob left after rule removal"


# ---------------------------------------------------------------------------
# F-073 (+ F-030 stopping branch): no sweep / enforce during core shutdown
# ---------------------------------------------------------------------------


async def test_suppression_expiry_during_shutdown_does_not_sweep(
    hass: HomeAssistant, freezer
):
    hass.states.async_set("light.a", "off")
    _hub, _rule, engine = await _setup(hass, target_entities=["light.a"])
    calls: list[str] = []
    hass.services.async_register(
        "light", "turn_off", lambda call: calls.append(call.data["entity_id"])
    )
    _end_grace(hass)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        "suppress",
        {"rule_id": engine.config.unique_id, "duration_minutes": 1},
        True,
    )
    hass.states.async_set("light.a", "on")  # drift while suppressed
    await hass.async_block_till_done()
    hass.set_state(CoreState.stopping)
    try:
        freezer.tick(timedelta(minutes=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert calls == [], "suppression expiry swept targets during shutdown"
    finally:
        hass.set_state(CoreState.running)


async def test_queued_enforce_silent_during_shutdown(hass: HomeAssistant):
    for eid in TARGETS:
        hass.states.async_set(eid, "on")
    _hub, _rule, _engine = await _setup(hass)
    calls, entered, release = _slow_service(hass, "light", "turn_off")
    _end_grace(hass)
    await asyncio.wait_for(entered.wait(), 5)
    hass.set_state(CoreState.stopping)
    try:
        release.set()
        await hass.async_block_till_done()
        assert calls == ["light.a"], "queued targets were commanded during shutdown"
    finally:
        hass.set_state(CoreState.running)


# ---------------------------------------------------------------------------
# F-078: unsupported_* repair clears when the raising rule is fixed / removed
# ---------------------------------------------------------------------------


def _unsupported_issue(hass: HomeAssistant):
    return ir.async_get(hass).async_get_issue(DOMAIN, "unsupported_state_light_banana")


async def _raise_banana(hass: HomeAssistant, **overrides):
    hass.states.async_set("light.a", "off")
    hub, rule, engine = await _setup(
        hass, target_entities=["light.a"], target_state="banana", **overrides
    )
    _end_grace(hass)
    await hass.async_block_till_done()
    hass.states.async_set("light.a", "on")
    await hass.async_block_till_done()
    assert _unsupported_issue(hass) is not None
    return hub, rule, engine


async def test_unsupported_state_repair_clears_after_options_fix(hass: HomeAssistant):
    _hub, rule, _engine = await _raise_banana(hass)
    hass.config_entries.async_update_entry(rule, options={"target_state": "off"})
    await hass.async_block_till_done()
    assert _unsupported_issue(hass) is None, "typo repair outlived the fix"


async def test_unsupported_state_repair_clears_after_rule_removal(hass: HomeAssistant):
    _hub, rule, _engine = await _raise_banana(hass)
    assert await hass.config_entries.async_remove(rule.entry_id)
    await hass.async_block_till_done()
    assert _unsupported_issue(hass) is None


async def test_unsupported_repair_kept_while_another_rule_holds_it(
    hass: HomeAssistant,
):
    _hub, rule, _engine = await _raise_banana(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        data=_rule_data(
            rule_id="other-rule",
            rule_name="Other Rule",
            target_entities=["light.b"],
            target_state="banana",
        ),
        title="Other Rule",
        unique_id="other-rule",
    )
    other.add_to_hass(hass)
    hass.states.async_set("light.b", "off")
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    _end_grace(hass)
    await hass.async_block_till_done()
    hass.states.async_set("light.b", "on")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_remove(rule.entry_id)
    await hass.async_block_till_done()
    assert _unsupported_issue(hass) is not None, "cleared while still raised"


# ---------------------------------------------------------------------------
# P-029: safety_status sensor disabled (not orphaned) when safety targets go
# ---------------------------------------------------------------------------


async def test_safety_status_sensor_disabled_then_reenabled_on_reconcile(
    hass: HomeAssistant,
):
    hass.states.async_set("lock.front", "locked")
    hass.states.async_set("light.a", "off")
    _hub, rule, _engine = await _setup(
        hass,
        target_entities=["lock.front"],
        trigger_states=["unlocked"],
        target_state="locked",
        safety_acknowledged=True,
    )
    reg = er.async_get(hass)
    eid = reg.async_get_entity_id("sensor", DOMAIN, f"{rule.entry_id}_safety_status")
    assert eid is not None and reg.async_get(eid).disabled_by is None

    hass.config_entries.async_update_entry(
        rule,
        options={
            "target_entities": ["light.a"],
            "trigger_states": ["on"],
            "target_state": "off",
        },
    )
    await hass.async_block_till_done()
    assert reg.async_get(eid).disabled_by is er.RegistryEntryDisabler.INTEGRATION

    hass.config_entries.async_update_entry(
        rule,
        options={
            "target_entities": ["lock.front"],
            "trigger_states": ["unlocked"],
            "target_state": "locked",
        },
    )
    await hass.async_block_till_done()
    assert reg.async_get(eid).disabled_by is None


async def test_safety_status_reenable_triggers_one_extra_delayed_reload(
    hass: HomeAssistant,
):
    """Lock current behaviour (mirrors F-012's verify twin): adding a safety
    target back reloads the entry once immediately (options write) and HA
    reloads it a SECOND time after RELOAD_AFTER_UPDATE_DELAY, because the
    safety_status re-enable is a registry disabled_by change. If this starts
    failing with 1 reload, the ponytail in sensor.py was paid down: update docs."""
    from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY

    safety = {
        "target_entities": ["lock.front"],
        "trigger_states": ["unlocked"],
        "target_state": "locked",
    }
    hass.states.async_set("lock.front", "locked")
    hass.states.async_set("light.a", "off")
    _hub, rule, _engine = await _setup(hass, safety_acknowledged=True, **safety)
    reg = er.async_get(hass)
    eid = reg.async_get_entity_id("sensor", DOMAIN, f"{rule.entry_id}_safety_status")
    now = dt_util.utcnow()

    async def advance() -> None:
        nonlocal now
        now += timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    def engine():
        return hass.data[DOMAIN]["engines"][rule.entry_id]

    hass.config_entries.async_update_entry(
        rule,
        options={
            "target_entities": ["light.a"],
            "trigger_states": ["on"],
            "target_state": "off",
        },
    )
    await hass.async_block_till_done()
    assert reg.async_get(eid).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    await advance()  # nothing pending
    seen = [engine()]

    hass.config_entries.async_update_entry(rule, options=safety)
    await hass.async_block_till_done()
    seen.append(engine())
    assert reg.async_get(eid).disabled_by is None
    await advance()
    seen.append(engine())
    await advance()  # and no third one
    seen.append(engine())

    # Each reload builds a new RuleEngine: [before re-add, reload #1, #2, same].
    assert len({id(e) for e in seen}) == 3
    assert seen[2] is seen[3]
