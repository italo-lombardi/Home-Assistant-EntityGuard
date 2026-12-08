"""F-002: follow (dynamic_state) on/off must drive domain-native services.

lock / cover / valve / vacuum / lawn_mower register no turn_on/turn_off, so the
former bare on/off → homeassistant.turn_on/off fallback was a silent no-op that
EG still counted as a successful enforce. The dynamic resolver now translates
on/off through FOLLOW_STATE_ALIASES into DOMAIN_SERVICE_MAP states.

A jammed lock is neither locked nor unlocked: it must never read compliant (any
desired direction) and must never confirm VERIFIED.

Every behavioural test here drives the real engine: async_setup, the real
startup-grace timer (async_fire_time_changed), real source/target state writes
(hass.states.async_set + async_block_till_done) and real HA service registry
mocks (async_mock_service).
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.entity_guard.const import (
    CONSECUTIVE_EXHAUSTION_LIMIT,
    DOMAIN_SERVICE_MAP,
    DOMAIN_STATE_OPTIONS,
    EVENT_ENFORCED,
    EVENT_LOOP_DETECTED,
    EVENT_UNREACHABLE,
    EVENT_VERIFIED,
    MODE_DYNAMIC_STATE,
    SOURCE_VALUE_FROM_STATE,
    STARTUP_GRACE_PERIOD_SECONDS,
    VERIFY_DELAY_SECONDS,
    VERIFY_MAX_ATTEMPTS,
    target_state_is_on,
)
from custom_components.entity_guard.models import RuleConfig
from custom_components.entity_guard.rule_engine import RuleEngine
from custom_components.entity_guard.storage import EntityGuardStore

SOURCE = "input_boolean.away"

# domain → (entity, on_service, off_service, on_state, off_state)
CASES = {
    "lock": ("lock.front", "unlock", "lock", "unlocked", "locked"),
    "cover": ("cover.garage", "open_cover", "close_cover", "open", "closed"),
    "valve": ("valve.main", "open_valve", "close_valve", "open", "closed"),
    "vacuum": ("vacuum.robo", "start", "return_to_base", "cleaning", "docked"),
    "lawn_mower": ("lawn_mower.mow", "start_mowing", "dock", "mowing", "docked"),
}


def _config(target: str, **overrides) -> RuleConfig:
    base = {
        "name": "Follow Native",
        "unique_id": f"uid-{target}",
        "target_entities": [target],
        "mode": MODE_DYNAMIC_STATE,
        "trigger_states": [],
        "target_state": "off",
        "delay_seconds": 0,
        "attribute": None,
        "operator": None,
        "threshold": None,
        "target_value": None,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 10,
        "safety_acknowledged": True,
        "source_entity": SOURCE,
        "follow_invert": False,
        "source_value_from": SOURCE_VALUE_FROM_STATE,
        "source_attribute": None,
    }
    base.update(overrides)
    return RuleConfig(**base)


def _engine(hass, config) -> RuleEngine:
    store = MagicMock(spec=EntityGuardStore)
    store.get_rule_state.return_value = {}
    store.set_rule_state.return_value = None
    return RuleEngine(hass, config, store, lambda: True)


async def _end_grace(hass) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=STARTUP_GRACE_PERIOD_SECONDS + 1)
    )
    await hass.async_block_till_done()


def test_follow_alias_lockstep():
    """Each alias pair must agree with the reached-check AND be drivable."""
    from custom_components.entity_guard.const import FOLLOW_STATE_ALIASES

    assert set(FOLLOW_STATE_ALIASES) == set(CASES)
    for domain, (on_state, off_state) in FOLLOW_STATE_ALIASES.items():
        assert target_state_is_on(domain, on_state) is True, domain
        assert target_state_is_on(domain, off_state) is False, domain
        assert on_state in DOMAIN_SERVICE_MAP[domain], domain
        assert off_state in DOMAIN_SERVICE_MAP[domain], domain
        assert on_state in DOMAIN_STATE_OPTIONS[domain], domain
        assert off_state in DOMAIN_STATE_OPTIONS[domain], domain
        assert CASES[domain][3:] == (on_state, off_state), domain


@pytest.mark.parametrize("domain", sorted(CASES))
async def test_follow_drives_native_service(hass: HomeAssistant, domain: str):
    """Real follow rule: grace-end sweep drives ON, a real source flip drives OFF.

    Pre-fix both legs went to homeassistant.turn_on/off (a no-op for these
    domains) and the native service was never called.
    """
    target, on_svc, off_svc, on_state, off_state = CASES[domain]
    on_calls = async_mock_service(hass, domain, on_svc)
    off_calls = async_mock_service(hass, domain, off_svc)
    ha_on = async_mock_service(hass, "homeassistant", "turn_on")
    ha_off = async_mock_service(hass, "homeassistant", "turn_off")
    enforced = []
    hass.bus.async_listen(
        EVENT_ENFORCED, callback(lambda e, out=enforced: out.append(e))
    )

    hass.states.async_set(SOURCE, "on")
    hass.states.async_set(target, off_state)
    engine = _engine(hass, _config(target))
    await engine.async_setup()
    try:
        # Upgrade scenario: first grace-end sweep actuates the device.
        await _end_grace(hass)
        assert [c.data["entity_id"] for c in on_calls] == [target]
        assert off_calls == []
        # Documented event target vocabulary stays follow:<src>:on|off.
        assert enforced[-1].data["target"] == f"follow:{SOURCE}:on"

        hass.states.async_set(target, on_state)  # device reached
        await hass.async_block_till_done()
        assert len(on_calls) == 1  # reached → no re-enforce

        hass.states.async_set(SOURCE, "off")
        await hass.async_block_till_done()
        assert [c.data["entity_id"] for c in off_calls] == [target]
        assert enforced[-1].data["target"] == f"follow:{SOURCE}:off"

        assert ha_on == [] and ha_off == []
    finally:
        await engine.async_unload()


async def test_jammed_lock_never_reads_compliant(hass: HomeAssistant):
    """Desired locked (source off): a jammed lock is NOT compliant → the grace
    sweep enforces lock.lock. Pre-fix jammed read 'off' = compliant and nothing
    was enforced. (Desired-unlocked needs no guard — jammed already reads not-on —
    so that direction is not a test of _never_reached and is not asserted here.)"""
    unlock = async_mock_service(hass, "lock", "unlock")
    lock = async_mock_service(hass, "lock", "lock")
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set("lock.front", "jammed")
    engine = _engine(hass, _config("lock.front"))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["entity_id"] for c in lock] == ["lock.front"]
        assert unlock == []
    finally:
        await engine.async_unload()


async def test_jammed_lock_never_verifies(hass: HomeAssistant):
    """Desired locked; the lock reports jammed after the lock command. The
    event-driven confirm and the deadline re-read must both treat jammed as
    not-reached: correctives, then UNREACHABLE — never VERIFIED. Pre-fix the
    jammed state_changed confirmed VERIFIED (a false 'secured')."""
    lock = async_mock_service(hass, "lock", "lock")
    verified, unreachable = [], []
    hass.bus.async_listen(
        EVENT_VERIFIED, callback(lambda e, out=verified: out.append(e))
    )
    hass.bus.async_listen(
        EVENT_UNREACHABLE, callback(lambda e, out=unreachable: out.append(e))
    )
    hass.states.async_set(SOURCE, "off")  # desired: locked
    hass.states.async_set("lock.front", "unlocked")
    engine = _engine(hass, _config("lock.front", verify_enabled=True))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert len(lock) == 1
        hass.states.async_set("lock.front", "jammed")  # real ACK: bolt jammed
        await hass.async_block_till_done()
        assert verified == []
        base = dt_util.utcnow()
        for k in range(1, VERIFY_MAX_ATTEMPTS + 2):
            async_fire_time_changed(
                hass, base + timedelta(seconds=k * (VERIFY_DELAY_SECONDS + 1))
            )
            await hass.async_block_till_done()
        assert verified == []
        assert len(unreachable) == 1
        # initial + correctives + the existing self-heal re-enter after exhaustion
        assert len(lock) == 1 + VERIFY_MAX_ATTEMPTS + 1
    finally:
        await engine.async_unload()


async def test_fixed_state_on_still_uses_homeassistant(hass: HomeAssistant):
    """Guard: the alias is dynamic-only. A fixed_state rule whose target_state is
    a literal 'on' on a vacuum keeps the homeassistant.turn_on resolution."""
    engine = _engine(
        hass,
        _config("vacuum.robo", mode="fixed_state", target_state="on"),
    )
    assert engine._resolve_service("vacuum.robo") == (
        "homeassistant",
        "turn_on",
        {"entity_id": "vacuum.robo"},
    )


# NEW-2: the same jammed semantics hold for a FIXED-state lock rule — jammed is a
# violation (enforced) and never reached (no VERIFIED, no ✓). One shared helper
# (_never_reached) feeds both the fixed and follow trigger decisions.


def _fixed_lock(target_state: str, trigger: str, **overrides) -> RuleConfig:
    return _config(
        "lock.front",
        mode="fixed_state",
        target_state=target_state,
        trigger_states=[trigger],
        source_entity=None,
        **overrides,
    )


@pytest.mark.parametrize(
    ("target_state", "trigger", "service"),
    [("locked", "unlocked", "lock"), ("unlocked", "locked", "unlock")],
)
async def test_fixed_state_jammed_lock_is_enforced(
    hass: HomeAssistant, target_state: str, trigger: str, service: str
):
    """Grace sweep on a jammed lock AND a live locked/unlocked → jammed transition
    both enforce the rule's target service. Pre-fix jammed ∉ trigger_states read
    compliant and nothing was sent."""
    calls = async_mock_service(hass, "lock", service)
    hass.states.async_set("lock.front", "jammed")
    engine = _engine(hass, _fixed_lock(target_state, trigger))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["entity_id"] for c in calls] == ["lock.front"]
        hass.states.async_set("lock.front", target_state)  # reached
        await hass.async_block_till_done()
        assert len(calls) == 1
        hass.states.async_set("lock.front", "jammed")  # live jam
        await hass.async_block_till_done()
        assert len(calls) == 2
    finally:
        await engine.async_unload()


@pytest.mark.parametrize(
    ("target_state", "trigger", "service", "start"),
    [
        ("locked", "unlocked", "lock", "unlocked"),
        ("unlocked", "locked", "unlock", "locked"),
    ],
)
async def test_fixed_state_jammed_lock_never_verifies(
    hass: HomeAssistant, target_state: str, trigger: str, service: str, start: str
):
    """Verify on; the lock reports jammed after the command. Event confirm and the
    deadline re-read must both read not-reached: correctives, then UNREACHABLE —
    never VERIFIED. Pre-fix the jammed ACK confirmed a false VERIFIED."""
    calls = async_mock_service(hass, "lock", service)
    verified, unreachable = [], []
    hass.bus.async_listen(
        EVENT_VERIFIED, callback(lambda e, out=verified: out.append(e))
    )
    hass.bus.async_listen(
        EVENT_UNREACHABLE, callback(lambda e, out=unreachable: out.append(e))
    )
    hass.states.async_set("lock.front", start)
    engine = _engine(hass, _fixed_lock(target_state, trigger, verify_enabled=True))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert len(calls) == 1
        hass.states.async_set("lock.front", "jammed")
        await hass.async_block_till_done()
        assert verified == []
        base = dt_util.utcnow()
        for k in range(1, VERIFY_MAX_ATTEMPTS + 2):
            async_fire_time_changed(
                hass, base + timedelta(seconds=k * (VERIFY_DELAY_SECONDS + 1))
            )
            await hass.async_block_till_done()
        assert verified == []
        assert len(unreachable) == 1
    finally:
        await engine.async_unload()


# NEVER_REACHED_STATES beyond lock: a vacuum / lawn_mower in `error` is neither
# docked nor working. Desired "off" (docked) read `error` as not-on = compliant →
# a false ✓ and a false VERIFIED on a robot stuck mid-floor / mid-lawn.
# domain → (entity, off_service, working_state)
ERROR_CASES = {
    "vacuum": ("vacuum.robo", "return_to_base", "cleaning"),
    "lawn_mower": ("lawn_mower.mow", "dock", "mowing"),
}


def _error_rule(domain: str, mode: str, **overrides) -> RuleConfig:
    target, _svc, working = ERROR_CASES[domain]
    if mode == "fixed_state":
        overrides = {
            "mode": "fixed_state",
            "target_state": "docked",
            "trigger_states": [working],
            "source_entity": None,
            **overrides,
        }
    return _config(target, **overrides)


@pytest.mark.parametrize("mode", ["dynamic_state", "fixed_state"])
@pytest.mark.parametrize("domain", sorted(ERROR_CASES))
async def test_error_robot_never_reads_compliant(
    hass: HomeAssistant, domain: str, mode: str
):
    """Desired docked; the robot sits in `error` → the grace sweep enforces the
    dock service, and a live docked → error transition enforces again. Pre-fix
    `error` read compliant (follow: not-on == desired off; fixed: not a trigger
    state) and nothing was sent."""
    target, svc, _working = ERROR_CASES[domain]
    calls = async_mock_service(hass, domain, svc)
    hass.states.async_set(SOURCE, "off")  # follow: desired docked
    hass.states.async_set(target, "error")
    engine = _engine(hass, _error_rule(domain, mode))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert [c.data["entity_id"] for c in calls] == [target]
        hass.states.async_set(target, "docked")  # reached
        await hass.async_block_till_done()
        assert len(calls) == 1
        hass.states.async_set(target, "error")  # live fault
        await hass.async_block_till_done()
        assert len(calls) == 2
    finally:
        await engine.async_unload()


@pytest.mark.parametrize("mode", ["dynamic_state", "fixed_state"])
@pytest.mark.parametrize("domain", sorted(ERROR_CASES))
async def test_error_robot_never_verifies(hass: HomeAssistant, domain: str, mode: str):
    """Verify on; the robot ACKs the dock command with `error`. The event-driven
    confirm and the deadline re-read both read not-reached: correctives, then
    UNREACHABLE — never VERIFIED. Pre-fix the `error` ACK confirmed VERIFIED."""
    target, svc, working = ERROR_CASES[domain]
    calls = async_mock_service(hass, domain, svc)
    verified, unreachable = [], []
    hass.bus.async_listen(
        EVENT_VERIFIED, callback(lambda e, out=verified: out.append(e))
    )
    hass.bus.async_listen(
        EVENT_UNREACHABLE, callback(lambda e, out=unreachable: out.append(e))
    )
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(target, working)
    engine = _engine(hass, _error_rule(domain, mode, verify_enabled=True))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert len(calls) == 1
        hass.states.async_set(target, "error")  # event path: real ACK = fault
        await hass.async_block_till_done()
        assert verified == []
        base = dt_util.utcnow()
        for k in range(1, VERIFY_MAX_ATTEMPTS + 2):  # deadline path
            async_fire_time_changed(
                hass, base + timedelta(seconds=k * (VERIFY_DELAY_SECONDS + 1))
            )
            await hass.async_block_till_done()
        assert verified == []
        assert len(unreachable) == 1
    finally:
        await engine.async_unload()


@pytest.mark.parametrize("mode", ["dynamic_state", "fixed_state"])
@pytest.mark.parametrize("domain", sorted(ERROR_CASES))
async def test_error_robot_fast_confirm_never_verifies(
    hass: HomeAssistant, domain: str, mode: str
):
    """Fast-confirm path: the device commits `error` DURING the (blocking) service
    call, so the enforce tail's synchronous re-read is the judge. It must read
    not-reached (no VERIFIED) and the cycle ends UNREACHABLE at the deadline."""
    target, svc, working = ERROR_CASES[domain]
    calls = []

    async def _faulting(call):
        calls.append(call)
        hass.states.async_set(target, "error")

    hass.services.async_register(domain, svc, _faulting)
    verified, unreachable = [], []
    hass.bus.async_listen(
        EVENT_VERIFIED, callback(lambda e, out=verified: out.append(e))
    )
    hass.bus.async_listen(
        EVENT_UNREACHABLE, callback(lambda e, out=unreachable: out.append(e))
    )
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(target, working)
    engine = _engine(hass, _error_rule(domain, mode, verify_enabled=True))
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert len(calls) >= 1
        assert verified == []
        base = dt_util.utcnow()
        for k in range(1, VERIFY_MAX_ATTEMPTS + 2):
            async_fire_time_changed(
                hass, base + timedelta(seconds=k * (VERIFY_DELAY_SECONDS + 1))
            )
            await hass.async_block_till_done()
        assert verified == []
        assert len(unreachable) == 1
    finally:
        await engine.async_unload()


# Bound (NEW-2 detail): a lock that STAYS jammed is re-commanded only until a
# loop guard suppresses the rule — never forever.


async def test_stuck_jammed_lock_is_bounded_with_verify(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
):
    """Verify on, fixed lock rule, lock jammed for good. Each verify cycle sends
    1 command + VERIFY_MAX_ATTEMPTS correctives, exhausts (UNREACHABLE fires once
    per streak) and self-heals into a new cycle; after CONSECUTIVE_EXHAUSTION_LIMIT
    exhaustions loop protection trips (cause unreachable_loop) and the rule is
    suppressed. From then on time passing sends NOTHING more."""
    calls = async_mock_service(hass, "lock", "lock")
    unreachable, loops = [], []
    hass.bus.async_listen(
        EVENT_UNREACHABLE, callback(lambda e, out=unreachable: out.append(e))
    )
    hass.bus.async_listen(
        EVENT_LOOP_DETECTED, callback(lambda e, out=loops: out.append(e))
    )
    hass.states.async_set("lock.front", "jammed")
    engine = _engine(hass, _fixed_lock("locked", "unlocked", verify_enabled=True))
    await engine.async_setup()
    try:
        freezer.tick(timedelta(seconds=STARTUP_GRACE_PERIOD_SECONDS + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert len(calls) == 1  # grace sweep: jammed is a violation
        for _ in range(100):
            if loops:
                break
            freezer.tick(timedelta(seconds=VERIFY_DELAY_SECONDS + 1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
        assert [e.data["cause"] for e in loops] == ["unreachable_loop"]
        assert len(unreachable) == 1
        cycle = 1 + VERIFY_MAX_ATTEMPTS
        assert len(calls) == CONSECUTIVE_EXHAUSTION_LIMIT * cycle
        bound = len(calls)
        for _ in range(20):  # well past any verify / self-heal timer
            freezer.tick(timedelta(seconds=VERIFY_DELAY_SECONDS + 1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
        assert len(calls) == bound
        assert len(loops) == 1
    finally:
        await engine.async_unload()


async def test_stuck_jammed_lock_is_bounded_by_rate_limit(hass: HomeAssistant):
    """Verify off: a jammed lock re-reporting (attribute churn while jammed) is
    re-commanded per event until max_enforcements_per_minute trips loop
    protection (cause rate_limit); later jammed events send nothing."""
    calls = async_mock_service(hass, "lock", "lock")
    loops = []
    hass.bus.async_listen(
        EVENT_LOOP_DETECTED, callback(lambda e, out=loops: out.append(e))
    )
    hass.states.async_set("lock.front", "locked")
    engine = _engine(
        hass, _fixed_lock("locked", "unlocked", max_enforcements_per_minute=3)
    )
    await engine.async_setup()
    try:
        await _end_grace(hass)
        assert calls == []
        for n in range(10):
            hass.states.async_set("lock.front", "jammed", {"n": n})
            await hass.async_block_till_done()
        assert [e.data["cause"] for e in loops] == ["rate_limit"]
        assert len(calls) == 3
        for n in range(10, 15):
            hass.states.async_set("lock.front", "jammed", {"n": n})
            await hass.async_block_till_done()
        assert len(calls) == 3
        assert len(loops) == 1
    finally:
        await engine.async_unload()
