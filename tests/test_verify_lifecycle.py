"""End-to-end verify-lifecycle tests on a REAL loaded integration.

Every test here sets up a real hub + rule config entry through
``hass.config_entries.async_setup`` and drives the behaviour under test through
the real surfaces: the hub master switch service, the Test-enforce button
service, ``hass.states.async_set`` into the engine's real state listener, and
``async_fire_time_changed`` for the real verify deadline / startup grace timers.
No getter swaps, no private-attribute injection standing in for the behaviour.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from itertools import groupby
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall, callback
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
    EVENT_CANCELLED,
    EVENT_ENFORCED,
    EVENT_LOOP_DETECTED,
    EVENT_UNREACHABLE,
    EVENT_VERIFIED,
    STARTUP_GRACE_PERIOD_SECONDS,
    VERIFY_DELAY_SECONDS,
)

TARGET = "light.test"
SOURCE = "input_boolean.src"


def _rule_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
        "rule_id": "verify-lifecycle-uuid",
        "rule_name": "Verify Lifecycle",
        "target_entities": [TARGET],
        "mode": "fixed_state",
        "trigger_states": ["on"],
        "target_state": "off",
        "delay_seconds": 0,
        "flags": [],
        "debounce_enabled": False,
        "debounce_seconds": 60,
        "max_enforcements_per_minute": 0,
        "safety_acknowledged": False,
        "verify_enabled": True,
    }
    data.update(overrides)
    return data


class _Harness:
    """A loaded hub + one rule entry, plus recorders for every EG verdict event."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.events: dict[str, list[dict[str, Any]]] = {}
        for ev in (
            EVENT_ENFORCED,
            EVENT_VERIFIED,
            EVENT_UNREACHABLE,
            EVENT_CANCELLED,
            EVENT_LOOP_DETECTED,
        ):
            self.events[ev] = []
            hass.bus.async_listen(
                ev, callback(lambda e, ev=ev: self.events[ev].append(dict(e.data)))
            )
        # Service-call recorders. `comply` decides whether the fake light moves.
        self.calls: list[ServiceCall] = []
        self.comply = False

        async def _light(call: ServiceCall) -> None:
            self.calls.append(call)
            if self.comply:
                desired = "off" if call.service == "turn_off" else "on"
                eids = call.data.get("entity_id", [])
                for eid in [eids] if isinstance(eids, str) else eids:
                    old = hass.states.get(eid)
                    attrs = dict(old.attributes) if old is not None else {}
                    hass.states.async_set(eid, desired, attrs)

        for svc in ("turn_on", "turn_off"):
            hass.services.async_register("light", svc, _light)
        self.rule_entry: MockConfigEntry | None = None

    async def setup(self, **rule_overrides: Any) -> None:
        hub = MockConfigEntry(
            domain=DOMAIN, data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB}, title="Hub"
        )
        hub.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(hub.entry_id)
        self.rule_entry = MockConfigEntry(
            domain=DOMAIN,
            data=_rule_data(**rule_overrides),
            title="Verify Lifecycle",
            unique_id="verify-lifecycle-uuid",
        )
        self.rule_entry.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(self.rule_entry.entry_id)
        await self.settle()

    @property
    def engine(self):
        return self.hass.data[DOMAIN]["engines"][self.rule_entry.entry_id]

    def entity(self, platform: str, uid_suffix: str, entry_id: str) -> str:
        eid = er.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{entry_id}_{uid_suffix}"
        )
        assert eid is not None, f"{platform} {uid_suffix} not registered"
        return eid

    @property
    def master_switch(self) -> str:
        hub = next(
            e
            for e in self.hass.config_entries.async_entries(DOMAIN)
            if e.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB
        )
        return self.entity("switch", "master_enabled", hub.entry_id)

    @property
    def rule_switch(self) -> str:
        return self.entity("switch", "enabled", self.rule_entry.entry_id)

    @property
    def test_enforce_button(self) -> str:
        return self.entity("button", "test_enforce", self.rule_entry.entry_id)

    async def settle(self) -> None:
        """Drain the loop. An in-call ACK cancels the enforcing eval task (the
        PR70 shielded pending_cancel path); the shielded service future is not a
        hass-tracked task, so one block_till_done can return before the enforce
        tail ran. Yield once more and drain again."""
        await self.hass.async_block_till_done()
        await asyncio.sleep(0)
        await self.hass.async_block_till_done()

    async def advance(self, seconds: float) -> None:
        self._now = getattr(self, "_now", dt_util.utcnow()) + timedelta(seconds=seconds)
        async_fire_time_changed(self.hass, self._now)
        await self.settle()

    async def end_grace(self) -> None:
        await self.advance(STARTUP_GRACE_PERIOD_SECONDS + 1)

    async def press_test_enforce(self) -> None:
        await self.hass.services.async_call(
            "button", "press", {"entity_id": self.test_enforce_button}, blocking=True
        )
        await self.settle()

    async def master(self, on: bool) -> None:
        await self.hass.services.async_call(
            "switch",
            "turn_on" if on else "turn_off",
            {"entity_id": self.master_switch},
            blocking=True,
        )
        await self.settle()


@pytest.fixture
async def harness(hass: HomeAssistant):
    # Card install needs the http component; it is frontend plumbing unrelated to
    # the engine, so stub it exactly like the sibling full-setup tests do.
    with patch(
        "custom_components.entity_guard._async_install_card", new_callable=AsyncMock
    ):
        h = _Harness(hass)
        yield h
    if h.rule_entry is not None:
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# F-001 — master OFF mid-window fires cancelled(master_off)
# ---------------------------------------------------------------------------


async def test_master_switch_off_mid_verify_fires_cancelled_master_off(harness):
    """Hub master switch OFF while an automatic verify is pending → exactly one
    entity_guard_enforced_cancelled(reason=master_off, forced=false)."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    hass.states.async_set(TARGET, "on")  # violation → automatic enforce
    await harness.settle()
    assert len(harness.events[EVENT_ENFORCED]) == 1
    assert TARGET in harness.engine._pending_verifications

    await harness.master(False)

    cancelled = harness.events[EVENT_CANCELLED]
    assert [c["reason"] for c in cancelled] == ["master_off"]
    assert cancelled[0]["forced"] is False
    assert cancelled[0]["target_entity_id"] == TARGET
    assert TARGET not in harness.engine._pending_verifications
    # Nothing else resolves the dropped cycle later.
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []


async def test_master_switch_off_mid_forced_verify_reports_forced(harness):
    """A forced (Test enforce button) cycle dropped by master OFF reports forced=true."""
    hass = harness.hass
    hass.states.async_set(TARGET, "on")
    await harness.setup()
    # Still inside startup grace: no automatic enforce, so the only cycle is the
    # user's forced one (force bypasses grace).
    assert harness.events[EVENT_ENFORCED] == []

    await harness.press_test_enforce()
    assert harness.events[EVENT_ENFORCED][-1]["forced"] is True
    assert TARGET in harness.engine._pending_verifications

    await harness.master(False)

    cancelled = harness.events[EVENT_CANCELLED]
    assert [c["reason"] for c in cancelled] == ["master_off"]
    assert cancelled[0]["forced"] is True


async def test_panic_stop_mid_verify_fires_disabled_not_master_off(harness):
    """panic_stop goes through set_enabled(False) first → cancelled(disabled);
    its later master dispatch finds nothing pending → no second master_off."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    hass.states.async_set(TARGET, "on")
    await harness.settle()
    assert TARGET in harness.engine._pending_verifications

    await hass.services.async_call(DOMAIN, "panic_stop", {}, blocking=True)
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["disabled"]


# ---------------------------------------------------------------------------
# F-003 / B-2 / F-019a — offline ends the cycle with cancelled(target_offline |
# source_offline); never VERIFIED, never a corrective
# ---------------------------------------------------------------------------


async def test_target_goes_unavailable_mid_window_cancels_target_offline(harness):
    """Event path: the target drops offline while the automatic verify is pending
    → one cancelled(target_offline), no corrective, no verdict later."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    hass.states.async_set(TARGET, "on")  # violation → enforce (deaf light)
    await harness.settle()
    assert len(harness.calls) == 1
    assert TARGET in harness.engine._pending_verifications

    hass.states.async_set(TARGET, "unavailable")
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["target_offline"]
    assert harness.events[EVENT_CANCELLED][0]["forced"] is False
    await harness.advance(VERIFY_DELAY_SECONDS * 4)
    assert len(harness.calls) == 1, "no corrective on an offline target"
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []
    assert len(harness.events[EVENT_CANCELLED]) == 1


async def test_forced_enforce_on_unavailable_target_cancels_not_verified(harness):
    """Fast-confirm path: Test enforce on an already-unavailable target (HA skips
    it without error, the call 'succeeds') → cancelled(target_offline, forced),
    never VERIFIED. Force does not bypass the offline drop."""
    hass = harness.hass
    hass.states.async_set(TARGET, "unavailable")
    await harness.setup()

    await harness.press_test_enforce()

    assert len(harness.calls) == 1
    assert harness.events[EVENT_VERIFIED] == []
    cancelled = harness.events[EVENT_CANCELLED]
    assert [c["reason"] for c in cancelled] == ["target_offline"]
    assert cancelled[0]["forced"] is True
    assert TARGET not in harness.engine._pending_verifications
    await harness.advance(VERIFY_DELAY_SECONDS * 4)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_VERIFIED] == []


async def test_offline_during_corrective_cancels_target_offline(harness):
    """The target drops offline inside the corrective's service await. The
    pending marker is kept for the whole await (F-019b), so the offline event
    drops the cycle right away → one cancelled(target_offline), no re-arm, no
    further corrective, no VERIFIED. (Before F-019b this event saw no pending
    cycle and the drop only happened at the NEXT deadline.)"""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    went_offline = False

    async def _deaf_then_offline(call: ServiceCall) -> None:
        nonlocal went_offline
        harness.calls.append(call)
        # Second call is the first corrective.
        if len(harness.calls) == 2:
            hass.states.async_set(TARGET, "unavailable")
            went_offline = True

    hass.services.async_register("light", "turn_off", _deaf_then_offline)

    hass.states.async_set(TARGET, "on")
    await harness.settle()
    assert len(harness.calls) == 1
    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # deadline 1 → corrective
    assert went_offline
    assert len(harness.calls) == 2
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["target_offline"]
    assert TARGET not in harness.engine._pending_verifications
    await harness.advance(VERIFY_DELAY_SECONDS * 4)
    assert len(harness.calls) == 2, "offline must drop, not count as not-reached"
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []


async def test_follow_source_goes_unavailable_mid_window_cancels_source_offline(
    harness,
):
    """Follow (dynamic_state) rule: the SOURCE goes unavailable while the verify
    is pending → cancelled(source_offline) at the deadline, no corrective, no
    VERIFIED (before: an undeterminable desired read as 'reached')."""
    hass = harness.hass
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(TARGET, "off")
    await harness.setup(
        mode="dynamic_state",
        source_entity=SOURCE,
        trigger_states=[],
        target_state=None,
    )
    await harness.end_grace()

    hass.states.async_set(SOURCE, "on")  # desired on → enforce turn_on (deaf)
    await harness.settle()
    assert len(harness.calls) == 1
    assert TARGET in harness.engine._pending_verifications

    hass.states.async_set(SOURCE, "unavailable")
    await harness.settle()
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["source_offline"]
    await harness.advance(VERIFY_DELAY_SECONDS * 4)
    assert len(harness.calls) == 1, "no corrective while the source is offline"
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []


async def test_follow_target_event_with_source_offline_cancels_not_verified(
    harness,
):
    """Event path: a target state event lands while the follow source is offline.
    Before the fix the event path read 'undeterminable' as reached and fired
    VERIFIED; now it drops the cycle as cancelled(source_offline)."""
    hass = harness.hass
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(TARGET, "off")
    await harness.setup(
        mode="dynamic_state",
        source_entity=SOURCE,
        trigger_states=[],
        target_state=None,
    )
    await harness.end_grace()

    hass.states.async_set(SOURCE, "on")
    await harness.settle()
    assert TARGET in harness.engine._pending_verifications

    hass.states.async_set(SOURCE, "unavailable")
    await harness.settle()
    hass.states.async_set(TARGET, "off", {"brightness": 1})  # target chatter
    await harness.settle()

    assert harness.events[EVENT_VERIFIED] == []
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["source_offline"]


async def test_group_target_with_dead_member_still_verifies_on_group_state(harness):
    """Group semantics unchanged: the gate reads the GROUP's own state. One dead
    member does not make the group offline → a complying group VERIFIES."""
    hass = harness.hass
    hass.states.async_set("light.member_a", "on")
    hass.states.async_set("light.member_b", "unavailable")
    hass.states.async_set(
        TARGET, "off", {"entity_id": ["light.member_a", "light.member_b"]}
    )
    await harness.setup()
    await harness.end_grace()
    harness.comply = True

    hass.states.async_set(
        TARGET, "on", {"entity_id": ["light.member_a", "light.member_b"]}
    )
    await harness.settle()

    assert len(harness.events[EVENT_VERIFIED]) == 1
    assert harness.events[EVENT_CANCELLED] == []


# ---------------------------------------------------------------------------
# F-009 / B-1 — correctives inside a forced cycle carry forced:true (payload
# only); the self-heal automatic re-entry stays forced:false
# ---------------------------------------------------------------------------


async def test_forced_cycle_correctives_carry_forced_true_self_heal_false(harness):
    """Test enforce on a deaf target (inside startup grace, so no automatic
    enforce interferes): the user's enforce and every corrective of that cycle
    report forced:true; once the cycle exhausts, no self-heal is armed inside
    the grace, and the grace-end re-check is an ENGINE enforce: forced:false."""
    hass = harness.hass
    hass.states.async_set(TARGET, "on")
    await harness.setup()

    await harness.press_test_enforce()
    for _ in range(3):  # deadline 1, 2 → correctives; deadline 3 → exhaust
        await harness.advance(VERIFY_DELAY_SECONDS + 1)

    forced_flags = [e["forced"] for e in harness.events[EVENT_ENFORCED]]
    # [user force, corrective 1, corrective 2]; no self-heal inside the dormant
    # grace (it is not armed there) ...
    assert forced_flags == [True, True, True]
    unreachable = harness.events[EVENT_UNREACHABLE]
    assert [u["forced"] for u in unreachable] == [True]
    # ... the grace-end re-check is the automatic follow-up: forced:false.
    await harness.end_grace()
    forced_flags = [e["forced"] for e in harness.events[EVENT_ENFORCED]]
    assert forced_flags == [True, True, True, False]


async def test_forced_cycle_corrective_skip_carries_forced_true(harness):
    """A corrective inside a forced cycle whose service call RAISES reports
    skipped(service_call_failed) with forced:true (payload only)."""
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.entity_guard.const import EVENT_SKIPPED

    hass = harness.hass
    skipped: list[dict[str, Any]] = []
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e.data)))

    async def _deaf_then_raise(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) > 1:
            raise HomeAssistantError("device gone")

    hass.services.async_register("light", "turn_off", _deaf_then_raise)
    hass.states.async_set(TARGET, "on")
    await harness.setup()

    await harness.press_test_enforce()
    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # deadline → corrective raises

    assert len(harness.calls) == 2
    assert [(s["reason"], s["forced"]) for s in skipped] == [
        ("service_call_failed", True)
    ]


# ---------------------------------------------------------------------------
# F-008 — WON'T FIX: lock current chatter behaviour. A deaf target that keeps
# emitting state_changed (attribute-only updates) resets the per-cycle attempt
# counter on every event, so the cycle never exhausts → no `unreachable`. Each
# still-violating chatter event also re-enters the reactive (counted) enforce.
# ---------------------------------------------------------------------------


async def _chatter(harness, rounds: int) -> None:
    """Deaf target stays 'on' (violating) but reports a new attribute value
    every 4 s — less than VERIFY_DELAY_SECONDS apart."""
    hass = harness.hass
    for i in range(1, rounds + 1):
        await harness.advance(2)
        hass.states.async_set(TARGET, "on", {"power": i})
        await harness.settle()
        await harness.advance(2)


async def test_chatter_rate_limit_off_keeps_retrying_never_unreachable(harness):
    """max_enforcements_per_minute=0: chatter keeps the cycle alive forever —
    attempts never reach VERIFY_MAX_ATTEMPTS, no unreachable, no loop_detected,
    and EG keeps commanding the target."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup(max_enforcements_per_minute=0)
    await harness.end_grace()
    hass.states.async_set(TARGET, "on", {"power": 0})
    await harness.settle()

    await _chatter(harness, 10)
    calls_mid = len(harness.calls)
    await _chatter(harness, 10)  # 80 s of chatter in total

    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.events[EVENT_LOOP_DETECTED] == []
    assert harness.events[EVENT_VERIFIED] == []
    # Still retrying in the second half: at least one command per verify delay.
    assert len(harness.calls) - calls_mid >= (10 * 4) // VERIFY_DELAY_SECONDS
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    assert harness.engine._verify_attempts.get(TARGET, 0) < VERIFY_MAX_ATTEMPTS
    # Option (b): the REPORTED counter is separate and never reset by chatter —
    # it keeps counting every command this still-open cycle sent.
    assert harness.engine._verify_sent[TARGET] > VERIFY_MAX_ATTEMPTS + 1


async def test_chatter_with_rate_limit_ends_as_loop_detected_rate_limit(harness):
    """With a rate limit the counted reactive re-enforces trip loop protection:
    the run ends as loop_detected(cause=rate_limit) — never `unreachable` — and
    the pending verify drops as cancelled(suppressed)."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup(max_enforcements_per_minute=10)
    await harness.end_grace()
    hass.states.async_set(TARGET, "on", {"power": 0})
    await harness.settle()

    await _chatter(harness, 20)

    assert [e["cause"] for e in harness.events[EVENT_LOOP_DETECTED]] == ["rate_limit"]
    assert harness.events[EVENT_UNREACHABLE] == []
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["suppressed"]
    calls_after_trip = len(harness.calls)
    await _chatter(harness, 3)
    assert len(harness.calls) == calls_after_trip, "suppressed rule stops commanding"


# ---------------------------------------------------------------------------
# F-012 / B-9 — ACCEPTED: verify OFF→ON costs one extra, HA-scheduled reload
# ~30 s later (re-enabling the INTEGRATION-disabled verify twins is a registry
# disabled_by change, which HA answers with a delayed entry reload).
# ---------------------------------------------------------------------------


async def test_verify_off_then_on_triggers_one_extra_delayed_reload(harness):
    """Lock current behaviour: turning verify back ON reloads the entry once
    immediately (options write) and HA reloads it a SECOND time after
    RELOAD_AFTER_UPDATE_DELAY — 2 reloads in total. If this starts failing with
    1 reload, the ponytail in binary_sensor.py was paid down: update docs."""
    from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY

    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()  # verify ON → the three verify twins are created
    entry_id = harness.rule_entry.entry_id
    verify_switch = harness.entity("switch", "verify_enabled", entry_id)
    verified_twin = harness.entity(
        "binary_sensor", "recently_enforced_verified", entry_id
    )
    reg = er.async_get(hass)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": verify_switch}, blocking=True
    )
    await harness.settle()
    assert reg.async_get(verified_twin).disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )
    await harness.advance(RELOAD_AFTER_UPDATE_DELAY + 1)  # nothing pending
    engines_seen = [harness.engine]

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": verify_switch}, blocking=True
    )
    await harness.settle()
    engines_seen.append(harness.engine)
    assert reg.async_get(verified_twin).disabled_by is None
    await harness.advance(RELOAD_AFTER_UPDATE_DELAY + 1)
    engines_seen.append(harness.engine)
    await harness.advance(RELOAD_AFTER_UPDATE_DELAY + 1)  # and no third one
    engines_seen.append(harness.engine)

    # Each reload builds a new RuleEngine: [before ON, reload #1, reload #2, same].
    assert len({id(e) for e in engines_seen}) == 3
    assert engines_seen[2] is engines_seen[3]
    assert engines_seen[2].config.verify_enabled is True


# ---------------------------------------------------------------------------
# F-017 / B-5 option (a) — Test enforce still ACTS on a disabled / master-off
# rule (test a rule before enabling it); panic_stop and master-off abort an
# in-flight multi-target force so the remaining targets are not commanded.
# ---------------------------------------------------------------------------

TARGETS3 = ["light.t1", "light.t2", "light.t3"]


def _status_recorder(harness) -> list[str]:
    """Every state the rule's REAL status sensor takes from now on."""
    status_eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    seen: list[str] = []

    @callback
    def _rec(event) -> None:
        new = event.data.get("new_state")
        if event.data.get("entity_id") == status_eid and new is not None:
            seen.append(new.state)

    harness.hass.bus.async_listen("state_changed", _rec)
    return seen


def _gated_turn_off(harness, gate_eid: str) -> tuple[asyncio.Event, asyncio.Event]:
    """light.turn_off that parks on `release` while commanding `gate_eid`
    (target 1 mid service await); `entered` is set once it is parked."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def _turn_off(call: ServiceCall) -> None:
        harness.calls.append(call)
        if call.data.get("entity_id") in (gate_eid, [gate_eid]):
            entered.set()
            await release.wait()

    harness.hass.services.async_register("light", "turn_off", _turn_off)
    return entered, release


def _commanded(harness) -> list[str]:
    out: list[str] = []
    for c in harness.calls:
        eids = c.data.get("entity_id", [])
        out.extend([eids] if isinstance(eids, str) else eids)
    return out


async def _off_rule_violating(harness, off: str) -> None:
    """Deaf target, grace over, then the rule (or the hub master) switched off
    and the target drifts: nothing automatic is sent."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")  # compliant → no automatic enforce
    await harness.setup()
    await harness.end_grace()
    if off == "rule":
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
        )
        await harness.settle()
    else:
        await harness.master(False)
    hass.states.async_set(TARGET, "on")  # violating, but the rule is off
    await harness.settle()
    assert harness.calls == []


@pytest.mark.parametrize(
    ("off", "idle"), [("rule", "disabled"), ("master", "master_disabled")]
)
async def test_force_on_off_rule_verdict_only_unreachable(harness, off, idle):
    """Owner decision 2026-12-10: a Test enforce on a disabled / master-off rule
    with verify on shows enforcing → verifying → the rule's off status, and
    judges the device ONCE: no corrective, no self-heal; a silent device ends
    unreachable (attempts 1)."""
    await _off_rule_violating(harness, off)
    seen = _status_recorder(harness)

    await harness.press_test_enforce()

    assert len(harness.calls) == 1
    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [True]
    assert harness.engine.current_status() == "verifying"
    await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert [
        (u["forced"], u["attempts"]) for u in harness.events[EVENT_UNREACHABLE]
    ] == [(True, 1)]
    assert harness.events[EVENT_CANCELLED] == []
    assert [k for k, _ in groupby(seen)] == ["enforcing", "verifying", idle], seen
    await harness.advance(120)
    assert len(harness.calls) == 1, "no corrective / self-heal on an off rule"
    assert harness.engine.current_status() == idle
    assert harness.engine._verdict_only == set()


@pytest.mark.parametrize(
    ("off", "idle"), [("rule", "disabled"), ("master", "master_disabled")]
)
async def test_force_on_off_rule_verdict_only_verified(harness, off, idle):
    """The device obeys: verified (attempts 1), then the rule's off status."""
    await _off_rule_violating(harness, off)
    harness.comply = True

    await harness.press_test_enforce()

    assert [(v["forced"], v["attempts"]) for v in harness.events[EVENT_VERIFIED]] == [
        (True, 1)
    ]
    assert harness.engine.current_status() == idle
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.engine._verdict_only == set()


async def test_force_on_off_rule_verify_off_sends_once(harness):
    """Verify off: enforcing for the send, then disabled; no verify cycle."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup(verify_enabled=False)
    await harness.end_grace()
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    seen = _status_recorder(harness)

    await harness.press_test_enforce()

    assert len(harness.calls) == 1
    assert [k for k, _ in groupby(seen)] == ["enforcing", "disabled"], seen
    assert TARGET not in harness.engine._pending_verifications


async def test_master_off_during_verdict_only_cycle_cancels(harness):
    """Rule disabled, Test enforce opens a verdict-only cycle; switching the
    hub master off DURING it still stops it: cancelled(master_off)."""
    await _off_rule_violating(harness, "rule")
    await harness.press_test_enforce()
    assert harness.engine.current_status() == "verifying"

    await harness.master(False)

    assert [(c["reason"], c["forced"]) for c in harness.events[EVENT_CANCELLED]] == [
        ("master_off", True)
    ]
    assert harness.engine.current_status() == "master_disabled"
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.engine._verdict_only == set()


def _obey_parked(harness) -> tuple[asyncio.Event, asyncio.Event]:
    """light.turn_off that obeys at once (in-call ACK) then parks on release."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def _turn_off(call: ServiceCall) -> None:
        harness.calls.append(call)
        harness.hass.states.async_set(TARGET, "off")
        entered.set()
        await release.wait()

    harness.hass.services.async_register("light", "turn_off", _turn_off)
    return entered, release


@pytest.mark.parametrize(
    ("off", "transition", "reason"),
    [("rule", "master", "master_off"), ("master", "rule", "disabled")],
)
async def test_off_transition_in_call_cancels_verdict_only(
    harness, off, transition, reason
):
    """Verdict-only cycle whose device obeys in-call; the OTHER off switch is
    turned off while the command is still in flight → cancelled(reason) at the
    return, not verified (the transition is recorded for the tail)."""
    hass = harness.hass
    await _off_rule_violating(harness, off)
    if off == "master":
        # Rule switch must be ON for the "disable during call" transition.
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": harness.rule_switch}, blocking=True
        )
        await harness.settle()
    entered, release = _obey_parked(harness)
    press = hass.async_create_task(harness.press_test_enforce())
    await asyncio.wait_for(entered.wait(), 5)

    # Direct call, no settle: settle would wait on the parked command.
    switch = harness.master_switch if transition == "master" else harness.rule_switch
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch}, blocking=True
    )
    release.set()
    await press
    await harness.settle()

    assert [(c["reason"], c["forced"]) for c in harness.events[EVENT_CANCELLED]] == [
        (reason, True)
    ]
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.engine._verdict_only == set()
    assert harness.engine._in_call_drop == {}


async def test_off_then_on_in_call_judges_live_state(harness):
    """Rule disabled, verdict-only press obeys in-call; master flapped off and
    back on, then the rule enabled, all while the command is in flight: at the
    return everything is active again, so the cycle is judged on live state
    (verified), same as a forced cycle on an enabled rule."""
    hass = harness.hass
    await _off_rule_violating(harness, "rule")
    entered, release = _obey_parked(harness)
    press = hass.async_create_task(harness.press_test_enforce())
    await asyncio.wait_for(entered.wait(), 5)

    for svc, eid in (
        ("turn_off", harness.master_switch),
        ("turn_on", harness.master_switch),
        ("turn_on", harness.rule_switch),
    ):
        await hass.services.async_call("switch", svc, {"entity_id": eid}, blocking=True)
    release.set()
    await press
    await harness.settle()

    assert harness.events[EVENT_CANCELLED] == []
    assert [(v["forced"], v["attempts"]) for v in harness.events[EVENT_VERIFIED]] == [
        (True, 1)
    ]
    assert harness.engine._in_call_drop == {}


@pytest.mark.parametrize("off", ["rule", "master"])
async def test_reactivating_rule_mid_verdict_only_cycle_runs_full_cycle(harness, off):
    """Rule (or master) switched back ON while a verdict-only cycle is open: it
    becomes a normal forced cycle — the deadline sends a corrective instead of
    ending unreachable at attempts 1."""
    hass = harness.hass
    await _off_rule_violating(harness, off)
    await harness.press_test_enforce()
    assert harness.engine.current_status() == "verifying"

    if off == "rule":
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": harness.rule_switch}, blocking=True
        )
        await harness.settle()
    else:
        await harness.master(True)
    assert harness.engine._verdict_only == set()
    sent = len(harness.calls)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert harness.events[EVENT_UNREACHABLE] == []
    assert len(harness.calls) == sent + 1  # a corrective, not a verdict
    assert harness.engine.current_status() == "verifying"


async def test_enabled_force_then_disable_mid_call_still_cancels(harness):
    """A force started on an ENABLED rule is not verdict-only: disabling the
    rule while its command is in flight ends it cancelled(disabled) at the
    return, as before."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    harness.calls.clear()
    harness.events[EVENT_CANCELLED].clear()
    entered, release = _gated_turn_off(harness, TARGET)
    press = hass.async_create_task(harness.press_test_enforce())
    await asyncio.wait_for(entered.wait(), 5)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    release.set()
    await press
    await harness.settle()

    assert [(c["reason"], c["forced"]) for c in harness.events[EVENT_CANCELLED]] == [
        ("disabled", True)
    ]
    assert harness.engine.current_status() == "disabled"


async def _force_three_and_park(harness):
    """3-target rule, all violating; press Test enforce (non-blocking for the
    test) and return once target 1's service call is parked mid-await."""
    hass = harness.hass
    for eid in TARGETS3:
        hass.states.async_set(eid, "on")
    await harness.setup(target_entities=TARGETS3, verify_enabled=False)
    entered, release = _gated_turn_off(harness, TARGETS3[0])
    press = hass.async_create_task(
        hass.services.async_call(
            "button", "press", {"entity_id": harness.test_enforce_button}, blocking=True
        )
    )
    await asyncio.wait_for(entered.wait(), 5)
    assert _commanded(harness) == [TARGETS3[0]]
    return press, release


async def test_panic_stop_aborts_in_flight_multi_target_force(harness):
    """Real panic_stop while target 1 of a 3-target force is mid service await
    (still inside startup grace, so no automatic enforce): targets 2 and 3 are
    never commanded."""
    hass = harness.hass
    press, release = await _force_three_and_park(harness)

    await hass.services.async_call(DOMAIN, "panic_stop", {}, blocking=True)
    release.set()
    await press
    await harness.settle()

    assert _commanded(harness) == [TARGETS3[0]]


async def test_master_off_aborts_in_flight_multi_target_force(harness):
    """Same via the REAL hub master switch (switch → signal_master_update
    dispatcher → engine): targets 2 and 3 are never commanded."""
    hass = harness.hass
    press, release = await _force_three_and_park(harness)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.master_switch}, blocking=True
    )
    release.set()
    await press
    await harness.settle()

    assert _commanded(harness) == [TARGETS3[0]]


# ---------------------------------------------------------------------------
# F-018 (+P-020/P-031) — the Test enforce button forwards the presser's user_id
# ---------------------------------------------------------------------------


async def test_button_press_forwards_user_id(harness, hass_admin_user):
    """button.press with a user Context → EVENT_ENFORCED.user_id and the status
    sensor's last_triggered_by carry that user."""
    from homeassistant.core import Context

    hass = harness.hass
    hass.states.async_set(TARGET, "on")
    await harness.setup()

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": harness.test_enforce_button},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    await harness.settle()

    assert harness.events[EVENT_ENFORCED][-1]["user_id"] == hass_admin_user.id
    status_eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    attrs = hass.states.get(status_eid).attributes
    assert attrs["last_triggered_by"] == hass_admin_user.id


async def test_button_press_without_user_reports_null(harness):
    """A press with no user (automation/system Context) → user_id null."""
    hass = harness.hass
    hass.states.async_set(TARGET, "on")
    await harness.setup()

    await harness.press_test_enforce()

    assert harness.events[EVENT_ENFORCED][-1]["user_id"] is None
    status_eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    assert hass.states.get(status_eid).attributes["last_triggered_by"] is None


# ---------------------------------------------------------------------------
# F-019b + P-004 — the pending marker is kept for the whole corrective await:
# disable / master-off during the retry fire cancelled; a clean corrective ACK
# confirms VERIFIED attempts=2 without the blind deadline wait; an exception
# leaves no stuck marker / status.
# ---------------------------------------------------------------------------


async def _park_in_corrective(harness, **rule):
    """Deaf target, automatic enforce, deadline → corrective whose service call
    parks mid-await. Returns the release Event."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup(**rule)
    await harness.end_grace()
    entered, release = _gated_turn_off(harness, TARGET)

    hass.states.async_set(TARGET, "on")  # violation → enforce #1 (parks too)
    await asyncio.wait_for(entered.wait(), 5)
    entered.clear()
    release.set()  # let the ORIGINAL enforce return (deaf: target stays on)
    await harness.settle()
    assert TARGET in harness.engine._pending_verifications
    release.clear()
    # Deadline → corrective; the fire task parks inside the corrective's await.
    harness._now = getattr(harness, "_now", dt_util.utcnow()) + timedelta(
        seconds=VERIFY_DELAY_SECONDS + 1
    )
    async_fire_time_changed(hass, harness._now)
    await asyncio.wait_for(entered.wait(), 5)
    assert len(harness.calls) == 2
    return release


async def test_disable_during_corrective_fires_cancelled_disabled_once(harness):
    hass = harness.hass
    release = await _park_in_corrective(harness)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    release.set()
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["disabled"]
    assert TARGET not in harness.engine._pending_verifications
    await harness.advance(VERIFY_DELAY_SECONDS * 4)
    assert len(harness.calls) == 2, "no re-arm / further corrective after disable"
    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.engine.current_status() == "disabled"


async def test_master_off_during_corrective_fires_cancelled_master_off(harness):
    hass = harness.hass
    release = await _park_in_corrective(harness)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.master_switch}, blocking=True
    )
    release.set()
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["master_off"]
    await harness.advance(VERIFY_DELAY_SECONDS * 4)
    assert len(harness.calls) == 2
    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert harness.engine.current_status() == "master_disabled"


async def test_clean_corrective_ack_verifies_attempts_2_without_deadline(harness):
    """P-004: the corrective's own ACK (single state event during its await)
    confirms VERIFIED attempts=2 in the same deadline tick — no second blind
    VERIFY_DELAY_SECONDS wait, and exactly one verdict."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    async def _deaf_then_comply(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) == 2:  # the corrective
            hass.states.async_set(TARGET, "off")

    hass.services.async_register("light", "turn_off", _deaf_then_comply)
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    assert len(harness.calls) == 1

    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # deadline → corrective ACKs

    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [2]
    assert TARGET not in harness.engine._pending_verifications
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.events[EVENT_VERIFIED]) == 1, "no second verdict"
    assert harness.events[EVENT_CANCELLED] == []
    assert len(harness.calls) == 2


async def test_corrective_reached_without_target_event_confirms_in_tick(harness):
    """In-tick re-read after the corrective await: a follow target becomes
    compliant during the corrective with NO target event (the SOURCE flipped
    desired to the target's current state) → VERIFIED attempts=2 right after
    the await, not at the next blind deadline."""
    hass = harness.hass
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(TARGET, "off")
    await harness.setup(
        mode="dynamic_state",
        source_entity=SOURCE,
        trigger_states=[],
        target_state=None,
    )
    await harness.end_grace()

    async def _turn_on(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) == 2:  # corrective: source flips, target untouched
            hass.states.async_set(SOURCE, "off")

    hass.services.async_register("light", "turn_on", _turn_on)
    hass.states.async_set(SOURCE, "on")  # desired on → deaf turn_on
    await harness.settle()
    assert len(harness.calls) == 1

    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [2]
    assert TARGET not in harness.engine._pending_verifications
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.events[EVENT_VERIFIED]) == 1


async def test_suppress_during_corrective_cancels_in_tick(harness):
    """An automatic cycle suppressed during the corrective await drops as
    cancelled(suppressed) at the suppress itself (owner decision 2026-12-10);
    the corrective's return finds the cycle gone (no re-arm, no further
    corrective, no second cancelled)."""
    hass = harness.hass
    release = await _park_in_corrective(harness)

    await hass.services.async_call(
        DOMAIN,
        "suppress",
        {"rule_id": "verify-lifecycle-uuid", "duration_minutes": 5},
        blocking=True,
    )
    release.set()
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["suppressed"]
    assert TARGET not in harness.engine._pending_verifications
    assert TARGET not in harness.engine._verify_sent  # post-corrective drop pops it
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.calls) == 2
    assert len(harness.events[EVENT_CANCELLED]) == 1


async def test_flags_unmet_during_corrective_cancels_in_tick(harness):
    """In-tick re-read goes through _verify_drop_reason first: an automatic
    cycle whose conditions go unmet during the corrective await drops as
    cancelled(flags_unmet) right after the await (no re-arm, no further
    corrective)."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    release = await _park_in_corrective(harness, **FLAG_RULE)

    hass.states.async_set(FLAG, "off")
    assert harness.events[EVENT_CANCELLED] == []
    release.set()
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["flags_unmet"]
    assert TARGET not in harness.engine._pending_verifications
    assert TARGET not in harness.engine._verify_sent  # post-corrective drop pops it
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.calls) == 2
    assert len(harness.events[EVENT_CANCELLED]) == 1


async def test_exception_during_corrective_leaves_no_stuck_marker(harness):
    """The corrective's service call itself is cancelled (integration raises
    CancelledError → _enforce re-raises) → no stuck pending marker, attempts
    dropped, status not left ENFORCING/VERIFYING."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    async def _deaf_then_cancel(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) == 2:
            raise asyncio.CancelledError

    hass.services.async_register("light", "turn_off", _deaf_then_cancel)
    hass.states.async_set(TARGET, "on")
    await harness.settle()

    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert len(harness.calls) == 2
    assert TARGET not in harness.engine._pending_verifications
    assert TARGET not in harness.engine._verify_attempts
    assert TARGET not in harness.engine._verify_sent
    assert harness.engine.current_status() not in ("enforcing", "verifying")
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []


async def test_group_fan_out_during_corrective_verifies_once(harness):
    """#66 during the retry: the corrective fans out over a group — an
    intermediate still-'on' group event (keep-alive) then the final 'off' —
    all inside the corrective await. Exactly one VERIFIED, no cancelled."""
    hass = harness.hass
    members = {"entity_id": ["light.member_a", "light.member_b"]}
    hass.states.async_set(TARGET, "off", members)
    await harness.setup()
    await harness.end_grace()

    async def _fan_out(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) == 2:  # corrective: member a off, then member b off
            hass.states.async_set(TARGET, "on", {**members, "brightness": 1})
            await asyncio.sleep(0)
            hass.states.async_set(TARGET, "off", members)

    hass.services.async_register("light", "turn_off", _fan_out)
    hass.states.async_set(TARGET, "on", members)
    await harness.settle()

    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    # attempts = commands the cycle sent (initial + 1 corrective), even though
    # the intermediate keep-alive event reset the give-up counter (F-008).
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [2]
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.events[EVENT_VERIFIED]) == 1
    assert harness.events[EVENT_CANCELLED] == []
    assert TARGET not in harness.engine._pending_verifications


# ---------------------------------------------------------------------------
# Q1 — drop-reason precedence is LOCKED (do not move): unloaded → disabled →
# master_off → suppressed → flags_unmet → target_offline → source_offline.
# One real-path scenario per overlapping combination.
# ---------------------------------------------------------------------------

FLAG = "input_boolean.flag"
FLAG_RULE = {"flags": [{"entity": FLAG, "match_state": "on"}]}
FOLLOW_RULE = {
    "mode": "dynamic_state",
    "source_entity": SOURCE,
    "trigger_states": [],
    "target_state": None,
}


async def _auto_cycle_pending(harness, **rule) -> None:
    """Deaf target, grace over, one automatic enforce → verify pending."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set(TARGET, "off")
    await harness.setup(**rule)
    await harness.end_grace()
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    assert TARGET in harness.engine._pending_verifications


async def _suppress(harness) -> None:
    await harness.hass.services.async_call(
        DOMAIN,
        "suppress",
        {"rule_id": "verify-lifecycle-uuid", "duration_minutes": 5},
        blocking=True,
    )
    await harness.settle()


async def _set(harness, eid: str, state: str) -> None:
    harness.hass.states.async_set(eid, state)
    await harness.settle()


async def _q1_suppressed_and_target_offline(harness) -> None:
    await _auto_cycle_pending(harness)
    await _suppress(harness)
    await _set(harness, TARGET, "unavailable")


async def _q1_flags_unmet_and_target_offline(harness) -> None:
    await _auto_cycle_pending(harness, **FLAG_RULE)
    await _set(harness, FLAG, "off")
    await _set(harness, TARGET, "unavailable")


async def _q1_forced_suppressed_and_target_offline(harness) -> None:
    harness.hass.states.async_set(TARGET, "on")
    await harness.setup()  # inside grace: no automatic enforce interferes
    await _suppress(harness)
    await harness.press_test_enforce()
    assert TARGET in harness.engine._pending_verifications
    await _set(harness, TARGET, "unavailable")


async def _q1_follow_target_and_source_offline(harness) -> None:
    hass = harness.hass
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(TARGET, "off")
    await harness.setup(**FOLLOW_RULE)
    await harness.end_grace()
    await _set(harness, SOURCE, "on")  # desired on → deaf turn_on
    assert TARGET in harness.engine._pending_verifications
    await _set(harness, SOURCE, "unavailable")
    await _set(harness, TARGET, "unavailable")


async def _follow_cycle_pending(harness, **rule) -> None:
    """Follow rule, deaf target, source on → automatic enforce → verify pending."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set(SOURCE, "off")
    hass.states.async_set(TARGET, "off")
    await harness.setup(**FOLLOW_RULE, **rule)
    await harness.end_grace()
    await _set(harness, SOURCE, "on")  # desired on → deaf turn_on
    assert TARGET in harness.engine._pending_verifications


async def _q1_suppressed_and_source_offline(harness) -> None:
    # The suppress itself drops the automatic cycle; the later source blip
    # must not add a second cancelled.
    await _follow_cycle_pending(harness)
    await _suppress(harness)
    await _set(harness, SOURCE, "unavailable")
    await harness.advance(VERIFY_DELAY_SECONDS + 1)


async def _q1_flags_unmet_and_source_offline(harness) -> None:
    await _follow_cycle_pending(harness, **FLAG_RULE)
    await _set(harness, FLAG, "off")
    await _set(harness, SOURCE, "unavailable")
    assert harness.events[EVENT_CANCELLED] == []
    await harness.advance(VERIFY_DELAY_SECONDS + 1)


async def _q1_suppressed_and_flags_unmet(harness) -> None:
    await _auto_cycle_pending(harness, **FLAG_RULE)
    await _suppress(harness)
    await _set(harness, FLAG, "off")
    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # deadline judges the cycle


@pytest.mark.parametrize(
    ("scenario", "reason", "forced"),
    [
        pytest.param(_q1_suppressed_and_target_offline, "suppressed", False, id="s+to"),
        pytest.param(
            _q1_flags_unmet_and_target_offline, "flags_unmet", False, id="f+to"
        ),
        pytest.param(
            _q1_forced_suppressed_and_target_offline,
            "target_offline",
            True,
            id="forced+s+to",
        ),
        pytest.param(
            _q1_follow_target_and_source_offline, "target_offline", False, id="to+so"
        ),
        pytest.param(_q1_suppressed_and_flags_unmet, "suppressed", False, id="s+f"),
        pytest.param(_q1_suppressed_and_source_offline, "suppressed", False, id="s+so"),
        pytest.param(
            _q1_flags_unmet_and_source_offline, "flags_unmet", False, id="f+so"
        ),
    ],
)
async def test_drop_reason_precedence_is_locked(harness, scenario, reason, forced):
    """When two drop reasons hold at once, exactly ONE cancelled fires with the
    higher-ranked reason (forced bypasses suppressed/flags_unmet, so offline
    wins there)."""
    await scenario(harness)

    cancelled = harness.events[EVENT_CANCELLED]
    assert [(c["reason"], c["forced"]) for c in cancelled] == [(reason, forced)]
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []


# ---------------------------------------------------------------------------
# F-019b x F-008, option (b) — the REPORTED attempts (EVENT_VERIFIED /
# EVENT_UNREACHABLE `attempts`) count every command the cycle sent (initial +
# correctives), are never reset mid-cycle, and are cleared when the cycle
# ends. The give-up counter keeps its F-008 reset-on-chatter semantics.
# ---------------------------------------------------------------------------


async def test_chatty_plug_obeying_on_retry_verifies_attempts_2(harness):
    """A plug that reports a power attribute (still 'on') during the corrective
    and then obeys: the chatter resets the give-up counter, but the verdict still
    reports the 2 commands actually sent."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()

    async def _chatty_then_comply(call: ServiceCall) -> None:
        harness.calls.append(call)
        if len(harness.calls) == 2:  # the corrective
            hass.states.async_set(TARGET, "on", {"power": 3.2})
            await asyncio.sleep(0)
            hass.states.async_set(TARGET, "off", {"power": 0})

    hass.services.async_register("light", "turn_off", _chatty_then_comply)
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [2]
    assert TARGET not in harness.engine._verify_sent


async def test_unreachable_reports_every_command_sent(harness):
    """Deaf target: initial + VERIFY_MAX_ATTEMPTS correctives → UNREACHABLE
    attempts == VERIFY_MAX_ATTEMPTS + 1, counter cleared at the verdict."""
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    for _ in range(VERIFY_MAX_ATTEMPTS + 1):
        await harness.advance(VERIFY_DELAY_SECONDS + 1)

    unreachable = harness.events[EVENT_UNREACHABLE]
    assert [u["attempts"] for u in unreachable] == [VERIFY_MAX_ATTEMPTS + 1]


async def _drop_disable(harness):
    await harness.hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    await harness.settle()


async def _reactivate_enable(harness):
    await harness.hass.services.async_call(
        "switch", "turn_on", {"entity_id": harness.rule_switch}, blocking=True
    )
    await harness.settle()


async def _drop_master(harness):
    await harness.master(False)


async def _reactivate_master(harness):
    await harness.master(True)


async def _drop_offline(harness):
    await _set(harness, TARGET, "unavailable")


async def _reactivate_online_violating(harness):
    await _set(harness, TARGET, "on")


async def _drop_suppressed_at_deadline(harness):
    await _suppress(harness)
    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # deadline drop


async def _drop_suppressed_reached_event(harness):
    # Event path, reached-but-dropped: the device complies late while the rule
    # is suppressed.
    await _suppress(harness)
    await _set(harness, TARGET, "off")


async def _reactivate_unsuppress(harness):
    await harness.hass.services.async_call(
        DOMAIN, "unsuppress", {"rule_id": "verify-lifecycle-uuid"}, blocking=True
    )
    await harness.settle()


async def _reactivate_unsuppress_then_violate(harness):
    await _reactivate_unsuppress(harness)
    await _set(harness, TARGET, "on")


@pytest.mark.parametrize(
    ("drop", "reactivate", "reason"),
    [
        pytest.param(_drop_disable, _reactivate_enable, "disabled", id="disabled"),
        pytest.param(_drop_master, _reactivate_master, "master_off", id="master_off"),
        pytest.param(
            _drop_offline,
            _reactivate_online_violating,
            "target_offline",
            id="target_offline",
        ),
        pytest.param(
            _drop_suppressed_at_deadline,
            _reactivate_unsuppress,
            "suppressed",
            id="suppressed_deadline",
        ),
        pytest.param(
            _drop_suppressed_reached_event,
            _reactivate_unsuppress_then_violate,
            "suppressed",
            id="suppressed_reached_event",
        ),
    ],
)
async def test_reported_attempts_cleared_by_drop_next_cycle_starts_at_1(
    harness, drop, reactivate, reason
):
    """A cycle that already sent 2 commands is dropped → its reported counter is
    gone AT THE DROP (asserted before anything re-arms, so a leaked entry cannot
    hide behind the next cycle's overwrite); the next cycle (re-activation,
    device now obeying) reports attempts=1."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # → corrective (2 sent)
    assert len(harness.calls) == 2
    assert harness.engine._verify_sent[TARGET] == 2

    await drop(harness)

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == [reason]
    assert TARGET not in harness.engine._verify_sent
    assert TARGET not in harness.engine._pending_verifications

    harness.comply = True
    await reactivate(harness)

    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]
    assert harness.engine._verify_sent == {}


@pytest.mark.parametrize("lapse_first", [True, False], ids=["lapse-obey", "obey-lapse"])
async def test_in_call_drop_clears_reported_attempts(harness, lapse_first):
    """In-call drop: the rule's flag lapses during the await and the device
    obeys, in either order → judged at the call's return on live state, the
    drop reason outranks the reach → cancelled(flags_unmet), and the cycle's
    reported counter is gone at once."""
    hass = harness.hass
    hass.states.async_set(FLAG, "on")
    hass.states.async_set(TARGET, "off")
    await harness.setup(**FLAG_RULE)
    await harness.end_grace()

    async def _obey_and_drop_flag(call: ServiceCall) -> None:
        harness.calls.append(call)
        if lapse_first:
            hass.states.async_set(FLAG, "off")
        hass.states.async_set(TARGET, "off")
        hass.states.async_set(FLAG, "off")

    hass.services.async_register("light", "turn_off", _obey_and_drop_flag)
    await _set(harness, TARGET, "on")

    assert len(harness.calls) == 1
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["flags_unmet"]
    assert harness.events[EVENT_VERIFIED] == []
    assert TARGET not in harness.engine._verify_sent
    assert TARGET not in harness.engine._pending_verifications


# ---------------------------------------------------------------------------
# F-040 — a manual force while an AUTOMATIC verify is pending SUPERSEDES it:
# a fresh forced cycle (both counters reset); the superseded automatic cycle
# ends silently (no verdict, no cancelled).
# ---------------------------------------------------------------------------


async def test_force_during_auto_verify_on_suppressed_rule_judges_device(harness):
    """Auto cycle pending, rule suppressed, user presses Test enforce (deaf
    target) → the suppress drops the automatic cycle at once (one
    cancelled(suppressed, forced=false)); the deadline then judges the FORCED
    cycle: a forced corrective, no second cancelled."""
    await _auto_cycle_pending(harness)
    await _suppress(harness)
    assert [(c["reason"], c["forced"]) for c in harness.events[EVENT_CANCELLED]] == [
        ("suppressed", False)
    ]
    await harness.press_test_enforce()
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [
        False,  # automatic enforce
        True,  # the press
        True,  # corrective of the forced cycle
    ]


async def test_force_during_auto_verify_ends_auto_cycle_silently(harness):
    """Auto cycle pending, the press makes the device obey in-call → exactly one
    verdict: the forced one. The superseded automatic cycle fires nothing."""
    await _auto_cycle_pending(harness)
    harness.comply = True
    await harness.press_test_enforce()

    assert [(v["forced"], v["attempts"]) for v in harness.events[EVENT_VERIFIED]] == [
        (True, 1)
    ]
    assert harness.events[EVENT_CANCELLED] == []
    await harness.advance(VERIFY_DELAY_SECONDS * 3)
    assert len(harness.events[EVENT_VERIFIED]) == 1


async def test_force_supersede_resets_attempts_no_instant_unreachable(harness):
    """The auto cycle already spent its correctives; a press then starts a FRESH
    forced budget: the next deadline is a corrective, not an instant
    UNREACHABLE, and the forced verdict reports its own commands."""
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    await _auto_cycle_pending(harness)
    for _ in range(VERIFY_MAX_ATTEMPTS):
        await harness.advance(VERIFY_DELAY_SECONDS + 1)
    await harness.press_test_enforce()
    for _ in range(VERIFY_MAX_ATTEMPTS):
        await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert harness.events[EVENT_UNREACHABLE] == []
    await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert [
        (u["forced"], u["attempts"]) for u in harness.events[EVENT_UNREACHABLE]
    ] == [(True, VERIFY_MAX_ATTEMPTS + 1)]


# ---------------------------------------------------------------------------
# F-036 — the self-heal re-entry after exhaustion honours the follow rule's
# per-direction delay, like every other enforce.
# ---------------------------------------------------------------------------


async def test_selfheal_reentry_uses_per_direction_delay(harness):
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    hass = harness.hass
    hass.states.async_set(SOURCE, "off")  # desired off
    hass.states.async_set(TARGET, "on")  # violating, deaf
    await harness.setup(delay_seconds=0, delay_off_seconds=300, **FOLLOW_RULE)
    await harness.end_grace()
    await harness.advance(301)  # off-direction delay → enforce #1
    assert len(harness.calls) == 1
    for _ in range(VERIFY_MAX_ATTEMPTS + 1):
        await harness.advance(VERIFY_DELAY_SECONDS + 1)
    assert len(harness.events[EVENT_UNREACHABLE]) == 1

    assert len(harness.calls) == VERIFY_MAX_ATTEMPTS + 1, "re-entry must wait"
    status = hass.states.get(
        harness.entity("sensor", "status", harness.rule_entry.entry_id)
    )
    due = dt_util.parse_datetime(status.attributes["pending_enforcement_due"][TARGET])
    assert 290 < (due - dt_util.now()).total_seconds() <= 300


# ---------------------------------------------------------------------------
# F-074 / F-075 — §9 self-heal streak (_consecutive_exhaustions): Clear History
# and suppression expiry do NOT reset it; disable→enable DOES (fresh budget).
# Streaks are built by real exhaustions (deaf target, real deadlines).
# ---------------------------------------------------------------------------


async def _deaf_rule_violating(harness) -> None:
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()
    hass.states.async_set(TARGET, "on")
    await harness.settle()


async def _exhaust_to(harness, streak: int) -> None:
    """Drive real verify deadlines until the self-heal streak reaches `streak`."""
    for _ in range(40):
        if harness.engine._consecutive_exhaustions.get(TARGET, 0) >= streak:
            return
        await harness.advance(VERIFY_DELAY_SECONDS + 1)
    raise AssertionError(f"streak never reached {streak}")


async def test_clear_history_keeps_selfheal_streak(harness):
    await _deaf_rule_violating(harness)
    await _exhaust_to(harness, 2)

    await harness.hass.services.async_call(
        DOMAIN, "clear_history", {"rule_id": "verify-lifecycle-uuid"}, blocking=True
    )
    await harness.settle()

    assert harness.engine._consecutive_exhaustions[TARGET] == 2


async def test_suppression_expiry_keeps_selfheal_streak(harness, freezer):
    await _deaf_rule_violating(harness)
    await _exhaust_to(harness, 2)
    await _suppress(harness)  # 5 min

    freezer.tick(timedelta(minutes=6))
    await harness.advance(6 * 60)  # expiry fires → re-arm sweep

    engine = harness.engine
    assert engine.state.suppressed_until is None, "suppression really expired"
    assert engine._consecutive_exhaustions[TARGET] == 2


async def test_reenable_gives_fresh_selfheal_budget(harness):
    """Streak at CONSECUTIVE_EXHAUSTION_LIMIT - 1, rule disabled and re-enabled,
    next real exhaustion counts 1 → a fresh UNREACHABLE, no unreachable_loop
    trip (without the reset it would be the LIMIT-th and trip)."""
    from custom_components.entity_guard.const import CONSECUTIVE_EXHAUSTION_LIMIT

    hass = harness.hass
    await _deaf_rule_violating(harness)
    await _exhaust_to(harness, CONSECUTIVE_EXHAUSTION_LIMIT - 1)
    assert len(harness.events[EVENT_UNREACHABLE]) == 1  # once per streak

    for svc in ("turn_off", "turn_on"):
        await hass.services.async_call(
            "switch", svc, {"entity_id": harness.rule_switch}, blocking=True
        )
        await harness.settle()
    await _exhaust_to(harness, 1)

    assert harness.engine._consecutive_exhaustions[TARGET] == 1
    assert harness.events[EVENT_LOOP_DETECTED] == []
    assert len(harness.events[EVENT_UNREACHABLE]) == 2


# ---------------------------------------------------------------------------
# F-018 follow-up — correctives inside a FORCED cycle carry the presser's
# user_id (and keep last_triggered_by); automatic correctives report null.
# ---------------------------------------------------------------------------


def _press_as(hass, button: str, user_id: str):
    from homeassistant.core import Context

    return hass.services.async_call(
        "button",
        "press",
        {"entity_id": button},
        blocking=True,
        context=Context(user_id=user_id),
    )


async def test_forced_cycle_correctives_carry_presser_user_id(harness, hass_admin_user):
    """User U presses Test enforce on a deaf bulb: the press and every corrective
    of that forced cycle report user_id U, and last_triggered_by stays U after the
    correctives. After exhaustion the automatic follow-up (the grace-end
    re-check; no self-heal is armed inside the grace) is an engine enforce →
    null."""
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    hass = harness.hass
    user = hass_admin_user.id
    hass.states.async_set(TARGET, "on")
    await harness.setup()  # inside grace: no automatic enforce interferes

    await _press_as(hass, harness.test_enforce_button, user)
    await harness.settle()
    for _ in range(VERIFY_MAX_ATTEMPTS):  # deadlines → correctives
        await harness.advance(VERIFY_DELAY_SECONDS + 1)

    enforced = harness.events[EVENT_ENFORCED]
    assert [(e["forced"], e["user_id"]) for e in enforced] == [(True, user)] * (
        VERIFY_MAX_ATTEMPTS + 1
    )
    status_eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    assert hass.states.get(status_eid).attributes["last_triggered_by"] == user

    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # exhaust (no self-heal in grace)
    assert [u["forced"] for u in harness.events[EVENT_UNREACHABLE]] == [True]
    assert enforced[VERIFY_MAX_ATTEMPTS + 1 :] == []
    await harness.end_grace()  # the grace-end re-check: an engine enforce → null
    assert [
        (e["forced"], e["user_id"]) for e in enforced[VERIFY_MAX_ATTEMPTS + 1 :]
    ] == [(False, None)]


async def test_automatic_cycle_corrective_reports_null_user_id(harness):
    """Regression guard (passes on base): an automatic cycle's corrective is EG
    acting → user_id null, last_triggered_by null."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup()
    await harness.end_grace()
    await _set(harness, TARGET, "on")
    await harness.advance(VERIFY_DELAY_SECONDS + 1)  # → corrective

    enforced = harness.events[EVENT_ENFORCED]
    assert [(e["forced"], e["user_id"]) for e in enforced] == [(False, None)] * 2
    status_eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    assert hass.states.get(status_eid).attributes["last_triggered_by"] is None


# ---------------------------------------------------------------------------
# F-040 accepted edge — a forced command that FAILS after superseding an
# automatic cycle: the replaced cycle reports nothing; the only signal is
# skipped(service_call_failed, forced:true).
# ---------------------------------------------------------------------------


async def test_forced_command_failure_after_supersede_reports_only_skipped(harness):
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.entity_guard.const import EVENT_SKIPPED

    hass = harness.hass
    skipped: list[dict[str, Any]] = []
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e.data)))
    await _auto_cycle_pending(harness)

    async def _raise(call: ServiceCall) -> None:
        harness.calls.append(call)
        raise HomeAssistantError("device gone")

    hass.services.async_register("light", "turn_off", _raise)
    await harness.press_test_enforce()
    for _ in range(4):
        await harness.advance(VERIFY_DELAY_SECONDS + 1)

    assert [(s["reason"], s["forced"]) for s in skipped] == [
        ("service_call_failed", True)
    ]
    assert harness.events[EVENT_VERIFIED] == []
    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.events[EVENT_CANCELLED] == []
    assert TARGET not in harness.engine._pending_verifications
    assert TARGET not in harness.engine._verify_sent  # superseded count popped
    assert len(harness.calls) == 2  # automatic enforce + the failed press only


# ---------------------------------------------------------------------------
# -51 m2 — the event-path offline drop falls back to target_offline when the
# live state disagrees with the event (defensive: never a reason-less cancelled).
# ---------------------------------------------------------------------------


async def test_offline_event_with_live_state_online_still_cancels_target_offline(
    harness,
):
    from homeassistant.core import State

    await _auto_cycle_pending(harness)
    # A state_changed whose new_state is offline while the state machine still
    # holds the online state (hand-built event on the real bus).
    harness.hass.bus.async_fire(
        "state_changed",
        {
            "entity_id": TARGET,
            "old_state": harness.hass.states.get(TARGET),
            "new_state": State(TARGET, "unavailable"),
        },
    )
    await harness.settle()

    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["target_offline"]


# ---------------------------------------------------------------------------
# -51 nit5 — a forced enforce on a DISABLED rule that takes a skip path
# (source_offline / no_service_mapping) never paints ARMED.
# ---------------------------------------------------------------------------


async def _disable_rule(harness) -> None:
    await harness.hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    await harness.settle()


async def test_forced_source_offline_skip_on_disabled_rule_never_paints_armed(
    harness,
):
    hass = harness.hass
    hass.states.async_set(SOURCE, "unavailable")
    hass.states.async_set(TARGET, "on")
    await harness.setup(**FOLLOW_RULE)
    await harness.end_grace()
    await _disable_rule(harness)
    seen = _status_recorder(harness)

    await harness.press_test_enforce()

    assert harness.calls == []
    assert "armed" not in seen, seen
    assert harness.engine.current_status() == "disabled"


async def test_forced_no_service_mapping_skip_on_disabled_rule_never_paints_armed(
    harness,
):
    hass = harness.hass
    hass.states.async_set(TARGET, "on")
    await harness.setup(target_state="cooking")  # light has no 'cooking' service
    await harness.end_grace()
    await _disable_rule(harness)
    seen = _status_recorder(harness)

    await harness.press_test_enforce()

    assert harness.calls == []
    assert "armed" not in seen, seen
    assert harness.engine.current_status() == "disabled"


async def test_forced_color_on_disabled_rule_sends_never_paints_armed(harness):
    """nit5 sibling: a forced colour enforce of a disabled rule on an OFF light
    sends (a force always sends) and the status stays disabled, never armed."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    await harness.setup(
        mode="fixed_attribute",
        trigger_states=[],
        target_state=None,
        attribute="rgb_color",
        target_value=[255, 0, 0],
        verify_enabled=False,
    )
    await harness.end_grace()
    await _disable_rule(harness)
    seen = _status_recorder(harness)

    await harness.press_test_enforce()

    assert len(harness.calls) == 1
    assert "armed" not in seen, seen
    assert harness.engine.current_status() == "disabled"


async def test_forced_source_value_unavailable_skip_on_disabled_rule_never_paints_armed(
    harness,
):
    """nit5 sibling: dynamic_attribute with an offline source → skip
    source_value_unavailable on a forced enforce of a disabled rule."""
    hass = harness.hass
    hass.states.async_set("input_number.src", "unavailable")
    hass.states.async_set(TARGET, "on", {"brightness": 10})
    await harness.setup(
        mode="dynamic_attribute",
        source_entity="input_number.src",
        trigger_states=[],
        target_state=None,
        attribute="brightness",
        verify_enabled=False,
    )
    await harness.end_grace()
    await _disable_rule(harness)
    seen = _status_recorder(harness)

    await harness.press_test_enforce()

    assert harness.calls == []
    assert "armed" not in seen, seen
    assert harness.engine.current_status() == "disabled"


# ---------------------------------------------------------------------------
# TRANSIT (Italo option a) — under verify, a target still MOVING (cover/valve
# opening/closing, lock locking/unlocking, vacuum/lawn_mower returning) is
# neither reached (no VERIFIED, no fast-confirm) nor a retry trigger (no
# corrective at the deadline): the cycle waits for the end state, up to a cap
# measured from the cycle's command (120 s; 600 s vacuum/lawn_mower). Past the
# cap it is stuck → normal correctives → unreachable. Transit that ends jammed /
# error follows the never-reached rule (never VERIFIED).
# ---------------------------------------------------------------------------

COVER = "cover.garage"
LOCK = "lock.front"
VACUUM = "vacuum.robo"
VALVE = "valve.water"
MOWER = "lawn_mower.m"


def _native_service(harness, domain: str, service: str, sets: str | None) -> None:
    """Register domain.service: records the call; sets the target to `sets`
    in-call (None = deaf)."""
    hass = harness.hass

    async def _svc(call: ServiceCall) -> None:
        harness.calls.append(call)
        if sets is not None:
            hass.states.async_set(call.data["entity_id"], sets)

    hass.services.async_register(domain, service, _svc)


async def _tick(harness, freezer, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(harness.hass)
    await harness.settle()


async def _transit_rule(harness, freezer, target: str, start: str, **rule) -> None:
    harness.hass.states.async_set(target, start)
    await harness.setup(target_entities=[target], **rule)
    await _tick(harness, freezer, STARTUP_GRACE_PERIOD_SECONDS + 1)


async def test_slow_cover_opening_verifies_at_end_without_corrective(harness, freezer):
    """Rule 'keep open' (trigger closed): open_cover → `opening` IN-CALL (the
    fast-confirm path) for 25 s → no VERIFIED, no corrective while moving;
    `open` lands → VERIFIED attempts=1, exactly one command."""
    _native_service(harness, "cover", "open_cover", "opening")
    await _transit_rule(
        harness, freezer, COVER, "open", trigger_states=["closed"], target_state="open"
    )
    await _set(harness, COVER, "closed")  # violation → open_cover → opening
    assert len(harness.calls) == 1
    assert harness.events[EVENT_VERIFIED] == []

    for _ in range(5):  # 25 s of real deadlines while still opening
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert harness.events[EVENT_VERIFIED] == []
    assert len(harness.calls) == 1, "no corrective while the cover is moving"
    assert COVER in harness.engine._pending_verifications

    await _set(harness, COVER, "open")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]
    assert len(harness.calls) == 1


async def test_cover_closing_is_not_reached_for_not_open_rule(harness, freezer):
    """Rule 'not open' (trigger open → close): `closing` arrives as a state
    EVENT after the call (the event path) → not VERIFIED while closing (closing
    is not a trigger state, so the old reached-check read it compliant);
    VERIFIED only once `closed`."""
    _native_service(harness, "cover", "close_cover", None)
    await _transit_rule(
        harness,
        freezer,
        COVER,
        "closed",
        trigger_states=["open"],
        target_state="closed",
    )
    await _set(harness, COVER, "open")  # violation → close_cover (no in-call move)
    await _set(harness, COVER, "closing")
    assert harness.events[EVENT_VERIFIED] == []
    await _tick(harness, freezer, VERIFY_DELAY_SECONDS + 1)  # deadline: waits
    assert harness.events[EVENT_VERIFIED] == []
    assert len(harness.calls) == 1

    await _set(harness, COVER, "closed")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]
    assert len(harness.calls) == 1


async def test_cover_stuck_opening_past_cap_retries_then_unreachable(harness, freezer):
    """A cover that stays `opening`: no corrective inside the 120 s cap; past
    it the cycle counts as stuck → normal correctives → unreachable."""
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    _native_service(harness, "cover", "open_cover", "opening")
    await _transit_rule(
        harness, freezer, COVER, "open", trigger_states=["closed"], target_state="open"
    )
    await _set(harness, COVER, "closed")
    for _ in range(115 // VERIFY_DELAY_SECONDS):  # up to 115 s
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.events[EVENT_VERIFIED] == []

    for _ in range(VERIFY_MAX_ATTEMPTS + 2):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1 + VERIFY_MAX_ATTEMPTS  # correctives resumed
    assert [u["attempts"] for u in harness.events[EVENT_UNREACHABLE]] == [
        VERIFY_MAX_ATTEMPTS + 1
    ]
    assert harness.events[EVENT_VERIFIED] == []


async def test_vacuum_returning_has_600s_cap(harness, freezer):
    """vacuum `returning` 300 s → still waiting (no corrective, no unreachable);
    stuck past 600 s → correctives → unreachable."""
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    _native_service(harness, "vacuum", "return_to_base", "returning")
    await _transit_rule(
        harness,
        freezer,
        VACUUM,
        "docked",
        trigger_states=["cleaning"],
        target_state="docked",
    )
    await _set(harness, VACUUM, "cleaning")
    for _ in range(300 // VERIFY_DELAY_SECONDS):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1
    assert harness.events[EVENT_UNREACHABLE] == []
    assert harness.events[EVENT_VERIFIED] == []

    for _ in range(300 // VERIFY_DELAY_SECONDS + VERIFY_MAX_ATTEMPTS + 2):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1 + VERIFY_MAX_ATTEMPTS
    assert len(harness.events[EVENT_UNREACHABLE]) == 1
    assert harness.events[EVENT_VERIFIED] == []


async def test_vacuum_rule_targeting_returning_verifies_on_returning(harness, freezer):
    """Regression guard (passes on base): a fixed rule whose target_state IS
    `returning` reaches its desired end state there — not a transit for it."""
    _native_service(harness, "vacuum", "return_to_base", "returning")
    await _transit_rule(
        harness,
        freezer,
        VACUUM,
        "returning",
        trigger_states=["cleaning"],
        target_state="returning",
    )
    await _set(harness, VACUUM, "cleaning")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]


async def test_lock_locking_then_jammed_never_verifies(harness, freezer):
    """lock.lock → `locking` (waits), then `jammed` → never-reached: never
    VERIFIED, correctives resume at once (no cap wait), bounded → unreachable."""
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    _native_service(harness, "lock", "lock", None)
    await _transit_rule(
        harness,
        freezer,
        LOCK,
        "locked",
        trigger_states=["unlocked"],
        target_state="locked",
    )
    await _set(harness, LOCK, "unlocked")
    await _set(harness, LOCK, "locking")
    await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1  # waiting on the move
    await _set(harness, LOCK, "jammed")
    for _ in range(VERIFY_MAX_ATTEMPTS + 1):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)

    assert harness.events[EVENT_VERIFIED] == []
    assert len(harness.events[EVENT_UNREACHABLE]) == 1
    # jammed is itself a violation: the reactive path re-commanded on the jammed
    # event, then the verify correctives ran.
    assert len(harness.calls) >= 1 + VERIFY_MAX_ATTEMPTS


async def test_vacuum_returning_then_error_never_verifies(harness, freezer):
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    _native_service(harness, "vacuum", "return_to_base", "returning")
    await _transit_rule(
        harness,
        freezer,
        VACUUM,
        "docked",
        trigger_states=["cleaning"],
        target_state="docked",
    )
    await _set(harness, VACUUM, "cleaning")
    await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    _native_service(harness, "vacuum", "return_to_base", None)  # now deaf
    await _set(harness, VACUUM, "error")
    for _ in range(VERIFY_MAX_ATTEMPTS + 2):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)

    assert harness.events[EVENT_VERIFIED] == []
    assert len(harness.events[EVENT_UNREACHABLE]) == 1


async def test_follow_lock_target_jammed_is_never_reached(harness, freezer):
    """dynamic_state branch of the never-reached rule: a follow target lock that
    is `jammed` is enforced and never VERIFIED."""
    hass = harness.hass
    # Pre-F-002 the follow resolver sends homeassistant.turn_on, post-F-002 the
    # native lock.unlock: register both (deaf) so this lock holds either way.
    _native_service(harness, "homeassistant", "turn_on", None)
    _native_service(harness, "lock", "unlock", None)
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(harness, freezer, LOCK, "unlocked", **FOLLOW_RULE)
    assert harness.calls == []  # unlocked == on → compliant
    await _set(harness, LOCK, "jammed")
    assert len(harness.calls) == 1
    for _ in range(3):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert harness.events[EVENT_VERIFIED] == []


# ---------------------------------------------------------------------------
# TRANSIT hardening (-51 round-4 review): drop reasons win mid-transit, unload
# mid-transit leaves nothing behind, hold re-arms never double the timer,
# reverse direction, valve / unlocking / lawn_mower rows of TRANSIT_STATES.
# ---------------------------------------------------------------------------


async def _in_transit_cover(harness, freezer) -> None:
    _native_service(harness, "cover", "open_cover", "opening")
    await _transit_rule(
        harness, freezer, COVER, "open", trigger_states=["closed"], target_state="open"
    )
    await _set(harness, COVER, "closed")
    assert COVER in harness.engine._pending_verifications
    await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert COVER in harness.engine._pending_verifications  # held, not retried


def _cover_cycle_clean(harness) -> None:
    e = harness.engine
    assert COVER not in e._pending_verifications
    assert COVER not in e._verify_sent
    assert COVER not in e._verify_attempts
    assert COVER not in e._forced_verifications


async def test_disable_mid_transit_cancels_disabled(harness, freezer):
    await _in_transit_cover(harness, freezer)
    await _disable_rule(harness)
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["disabled"]
    _cover_cycle_clean(harness)
    await _tick(harness, freezer, 200)
    assert len(harness.calls) == 1 and harness.events[EVENT_VERIFIED] == []


async def test_master_off_mid_transit_cancels_master_off(harness, freezer):
    await _in_transit_cover(harness, freezer)
    await harness.master(False)
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["master_off"]
    _cover_cycle_clean(harness)


async def test_suppress_mid_transit_cancels_suppressed(harness, freezer):
    await _in_transit_cover(harness, freezer)
    await _suppress(harness)
    await _tick(harness, freezer, VERIFY_DELAY_SECONDS + 1)
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["suppressed"]
    _cover_cycle_clean(harness)
    assert len(harness.calls) == 1


async def test_offline_mid_transit_cancels_target_offline(harness, freezer):
    await _in_transit_cover(harness, freezer)
    await _set(harness, COVER, "unavailable")
    assert [c["reason"] for c in harness.events[EVENT_CANCELLED]] == ["target_offline"]
    _cover_cycle_clean(harness)


async def test_unload_mid_transit_leaves_nothing(harness, freezer):
    await _in_transit_cover(harness, freezer)
    eng = harness.engine
    await harness.hass.config_entries.async_unload(harness.rule_entry.entry_id)
    await harness.hass.async_block_till_done()
    assert eng._pending_verifications == {} and eng._verify_sent == {}
    assert eng._verify_attempts == {}
    await _tick(harness, freezer, 300)
    assert harness.events[EVENT_CANCELLED] == []
    assert harness.events[EVENT_VERIFIED] == []


async def test_transit_hold_rearms_keep_one_timer_then_verify(harness, freezer):
    await _in_transit_cover(harness, freezer)
    for _ in range(10):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.engine._pending_verifications) == 1
    await _set(harness, COVER, "open")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]
    _cover_cycle_clean(harness)
    await _tick(harness, freezer, 300)
    assert len(harness.events[EVENT_VERIFIED]) == 1 and len(harness.calls) == 1


async def test_reverse_direction_closing_while_desired_open_holds(harness, freezer):
    _native_service(harness, "cover", "open_cover", "closing")  # moves WRONG way
    await _transit_rule(
        harness, freezer, COVER, "open", trigger_states=["closed"], target_state="open"
    )
    await _set(harness, COVER, "closed")
    for _ in range(5):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert harness.events[EVENT_VERIFIED] == [] and len(harness.calls) == 1
    await _set(harness, COVER, "open")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]


async def test_valve_opening_holds_then_verifies(harness, freezer):
    _native_service(harness, "valve", "open_valve", "opening")
    await _transit_rule(
        harness, freezer, VALVE, "open", trigger_states=["closed"], target_state="open"
    )
    await _set(harness, VALVE, "closed")
    for _ in range(5):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert harness.events[EVENT_VERIFIED] == [] and len(harness.calls) == 1
    await _set(harness, VALVE, "open")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]


async def test_lock_unlocking_ack_is_not_fast_confirmed(harness, freezer):
    _native_service(harness, "lock", "unlock", "unlocking")
    await _transit_rule(
        harness,
        freezer,
        LOCK,
        "unlocked",
        trigger_states=["locked"],
        target_state="unlocked",
    )
    await _set(harness, LOCK, "locked")
    for _ in range(5):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert harness.events[EVENT_VERIFIED] == [] and len(harness.calls) == 1
    await _set(harness, LOCK, "unlocked")
    assert [v["attempts"] for v in harness.events[EVENT_VERIFIED]] == [1]


async def test_lawn_mower_returning_has_600s_cap(harness, freezer):
    from custom_components.entity_guard.const import VERIFY_MAX_ATTEMPTS

    _native_service(harness, "lawn_mower", "dock", "returning")
    await _transit_rule(
        harness,
        freezer,
        MOWER,
        "docked",
        trigger_states=["mowing"],
        target_state="docked",
    )
    await _set(harness, MOWER, "mowing")
    for _ in range(300 // VERIFY_DELAY_SECONDS):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1 and harness.events[EVENT_UNREACHABLE] == []
    for _ in range(300 // VERIFY_DELAY_SECONDS + VERIFY_MAX_ATTEMPTS + 2):
        await _tick(harness, freezer, VERIFY_DELAY_SECONDS)
    assert len(harness.calls) == 1 + VERIFY_MAX_ATTEMPTS
    assert len(harness.events[EVENT_UNREACHABLE]) == 1


# ---------------------------------------------------------------------------
# PR #88 review M1: a FOLLOW target moving toward desired (F-002 native lock /
# cover / valve / vacuum services x TRANSIT_STATES) is not a violation. Before
# the fix every transit state event re-sent the command (a moving bolt / door
# hit again each tick) and a normal garage-door open tripped loop protection.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("verify", [False, True])
async def test_follow_lock_unlocking_is_not_recommanded(harness, freezer, verify):
    hass = harness.hass
    _native_service(harness, "lock", "unlock", "unlocking")
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(
        harness, freezer, LOCK, "locked", verify_enabled=verify, **FOLLOW_RULE
    )
    assert len(harness.calls) == 1  # grace-end sweep: locked vs on → unlock
    await _set(harness, LOCK, "unlocking")  # a plain transit event
    assert len(harness.calls) == 1, "bolt already moving must not be re-commanded"
    await _set(harness, LOCK, "unlocked")
    assert len(harness.calls) == 1


@pytest.mark.parametrize("verify", [False, True])
async def test_follow_cover_opening_ticks_never_trip_loop_protection(
    harness, freezer, verify
):
    from custom_components.entity_guard.const import EVENT_LOOP_DETECTED

    hass = harness.hass
    loops: list[Any] = []
    hass.bus.async_listen(EVENT_LOOP_DETECTED, callback(lambda e: loops.append(e)))
    _native_service(harness, "cover", "open_cover", "opening")
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(
        harness,
        freezer,
        COVER,
        "closed",
        verify_enabled=verify,
        max_enforcements_per_minute=10,
        **FOLLOW_RULE,
    )
    assert len(harness.calls) == 1
    for pos in range(1, 16):  # 15 position ticks while still opening
        hass.states.async_set(COVER, "opening", {"current_position": pos * 6})
        await harness.settle()
    assert len(harness.calls) == 1
    assert loops == []
    assert harness.engine.current_status() != "suppressed"
    await _set(harness, COVER, "open")
    assert len(harness.calls) == 1


async def test_follow_cover_moving_away_from_desired_is_enforced(harness, freezer):
    hass = harness.hass
    _native_service(harness, "cover", "open_cover", None)
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(
        harness, freezer, COVER, "open", verify_enabled=False, **FOLLOW_RULE
    )
    assert harness.calls == []
    await _set(harness, COVER, "closing")  # heading OFF while desired ON
    assert [c.service for c in harness.calls] == ["open_cover"]


async def test_follow_vacuum_returning_with_desired_off_is_not_recommanded(
    harness, freezer
):
    hass = harness.hass
    _native_service(harness, "vacuum", "return_to_base", "returning")
    hass.states.async_set(SOURCE, "off")
    await _transit_rule(
        harness, freezer, VACUUM, "cleaning", verify_enabled=False, **FOLLOW_RULE
    )
    assert len(harness.calls) == 1  # cleaning vs off → return_to_base
    for _ in range(5):
        await _set(harness, VACUUM, "returning")
        hass.states.async_set(VACUUM, "returning", {"battery_level": 50})
        await harness.settle()
    assert len(harness.calls) == 1


async def test_transit_target_compliance_is_null_while_moving(harness, freezer):
    hass = harness.hass
    _native_service(harness, "cover", "open_cover", "opening")
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(
        harness, freezer, COVER, "closed", verify_enabled=False, **FOLLOW_RULE
    )
    assert harness.engine.target_compliance() == {COVER: None}
    await _set(harness, COVER, "open")
    assert harness.engine.target_compliance() == {COVER: True}


async def test_cooldown_recheck_skipped_while_verify_pending(harness, freezer):
    """PR #88 review m1: debounce (3 s) shorter than the verify window (5 s): the
    cooldown-end re-check must not send an extra command while the verify cycle
    owns the entity, so the reported attempts stay true."""
    _native_service(harness, "light", "turn_off", None)  # deaf
    await _transit_rule(
        harness, freezer, TARGET, "off", debounce_enabled=True, debounce_seconds=3
    )
    await _set(harness, TARGET, "on")
    assert len(harness.calls) == 1
    await _tick(harness, freezer, 4)  # cooldown ended at 3 s, verify pending
    assert len(harness.calls) == 1
    await _tick(harness, freezer, 2)  # 6 s: verify deadline → one corrective
    assert len(harness.calls) == 2
    assert harness.engine._verify_sent[TARGET] == 2


async def test_follow_cover_stuck_opening_past_cap_is_recommanded(harness, freezer):
    """A follow target still `opening` past its TRANSIT cap (120 s) counts as
    stuck: the next state event is judged normally and re-commanded."""
    hass = harness.hass
    _native_service(harness, "cover", "open_cover", "opening")
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(
        harness, freezer, COVER, "closed", verify_enabled=False, **FOLLOW_RULE
    )
    assert len(harness.calls) == 1
    await _tick(harness, freezer, 60)
    hass.states.async_set(COVER, "opening", {"current_position": 40})
    await harness.settle()
    assert len(harness.calls) == 1  # inside the cap: still moving
    assert harness.engine.target_compliance() == {COVER: None}
    await _tick(harness, freezer, 61)
    # Past the cap compliance agrees with the trigger decision: stuck → ⚠.
    assert harness.engine.target_compliance() == {COVER: False}
    hass.states.async_set(COVER, "opening", {"current_position": 41})
    await harness.settle()
    # 121 s in `opening`: stuck → judged normally and re-commanded (the stub
    # answers `opening` again, so a still-stuck mover keeps being re-sent,
    # bounded by the rate limit, like any never-reached target).
    assert len(harness.calls) >= 2


async def test_follow_stuck_heading_off_past_cap_is_recommanded(harness, freezer):
    """A follow mover stuck heading OFF (vacuum `returning`, desired docked) past
    its cap is never reached in either direction: re-commanded, ⚠ compliance.
    Inside the cap it is left alone."""
    hass = harness.hass
    _native_service(harness, "vacuum", "return_to_base", "returning")
    hass.states.async_set(SOURCE, "off")
    await _transit_rule(
        harness, freezer, VACUUM, "cleaning", verify_enabled=False, **FOLLOW_RULE
    )
    assert len(harness.calls) == 1
    await _tick(harness, freezer, 590)
    hass.states.async_set(VACUUM, "returning", {"battery_level": 40})
    await harness.settle()
    assert len(harness.calls) == 1  # inside the 600 s cap: still moving
    assert harness.engine.target_compliance() == {VACUUM: None}
    await _tick(harness, freezer, 20)
    assert harness.engine.target_compliance() == {VACUUM: False}
    hass.states.async_set(VACUUM, "returning", {"battery_level": 39})
    await harness.settle()
    assert len(harness.calls) >= 2  # 610 s in `returning`: stuck → re-commanded


@pytest.mark.parametrize("verify", [False, True])
async def test_follow_slow_mover_past_cap_is_nudged_once_not_per_tick(
    harness, freezer, verify
):
    """A healthy slow blind (200 s `closing`, position tick every 5 s, rate limit
    10/min) past the 120 s cap gets ONE re-send per transit episode, never a
    per-tick stream that trips loop protection and suppresses the rule."""
    from custom_components.entity_guard.const import EVENT_LOOP_DETECTED

    hass = harness.hass
    loops: list[Any] = []
    hass.bus.async_listen(EVENT_LOOP_DETECTED, callback(lambda e: loops.append(e)))
    _native_service(harness, "cover", "close_cover", None)
    hass.states.async_set(SOURCE, "off")
    await _transit_rule(
        harness,
        freezer,
        COVER,
        "open",
        verify_enabled=verify,
        max_enforcements_per_minute=10,
        **FOLLOW_RULE,
    )
    assert len(harness.calls) == 1
    await _set(harness, COVER, "closing")
    for pos in range(40):  # 200 s of ticks
        await _tick(harness, freezer, 5)
        hass.states.async_set(COVER, "closing", {"current_position": 100 - pos})
        await harness.settle()
    trigger_sends = [c for c in harness.calls if c.service == "close_cover"]
    assert loops == []
    assert harness.engine.current_status() != "suppressed"
    assert harness.engine.target_compliance() == {COVER: False}  # stuck: ⚠
    if not verify:
        assert len(trigger_sends) == 2  # initial + one nudge past the cap
    await _set(harness, COVER, "closed")
    assert harness.engine.target_compliance() == {COVER: True}


async def test_follow_stuck_mover_reflip_starts_new_episode(harness, freezer):
    hass = harness.hass
    _native_service(harness, "cover", "close_cover", None)
    hass.states.async_set(SOURCE, "off")
    await _transit_rule(
        harness, freezer, COVER, "open", verify_enabled=False, **FOLLOW_RULE
    )
    await _set(harness, COVER, "closing")
    await _tick(harness, freezer, 130)
    hass.states.async_set(COVER, "closing", {"current_position": 50})
    await harness.settle()
    assert len(harness.calls) == 2  # first nudge
    hass.states.async_set(COVER, "closing", {"current_position": 49})
    await harness.settle()
    assert len(harness.calls) == 2  # same episode: no second nudge
    await _set(harness, COVER, "stopped")  # real flip ends the episode
    await _set(harness, COVER, "closing")
    await _tick(harness, freezer, 130)
    hass.states.async_set(COVER, "closing", {"current_position": 30})
    await harness.settle()
    assert harness.calls[-1].service == "close_cover"
    assert len([c for c in harness.calls if c.service == "close_cover"]) >= 3


async def test_follow_mover_heading_away_ignoring_command_is_sent_once(
    harness, freezer
):
    """Desired closed, a gate keeps `opening` (local override ignores close) with
    position ticks: one close per transit episode, not one per tick."""
    from custom_components.entity_guard.const import EVENT_LOOP_DETECTED

    hass = harness.hass
    loops: list[Any] = []
    hass.bus.async_listen(EVENT_LOOP_DETECTED, callback(lambda e: loops.append(e)))
    _native_service(harness, "cover", "close_cover", None)  # ignored
    hass.states.async_set(SOURCE, "off")
    await _transit_rule(
        harness,
        freezer,
        COVER,
        "closed",
        verify_enabled=False,
        max_enforcements_per_minute=10,
        **FOLLOW_RULE,
    )
    assert harness.calls == []
    await _set(harness, COVER, "opening")
    for pos in range(20):
        await _tick(harness, freezer, 2)
        hass.states.async_set(COVER, "opening", {"current_position": pos * 5})
        await harness.settle()
    assert len(harness.calls) == 1
    assert loops == []


async def test_follow_stuck_mover_source_flip_is_a_new_demand(harness, freezer):
    """The once-per-episode guard is keyed by direction too: a cover wedged in
    `opening` (desired on, nudged once) gets exactly one close_cover when the
    source flips off mid-episode, then none per tick."""
    hass = harness.hass
    _native_service(harness, "cover", "open_cover", "opening")
    _native_service(harness, "cover", "close_cover", None)  # deaf
    hass.states.async_set(SOURCE, "on")
    await _transit_rule(
        harness, freezer, COVER, "closed", verify_enabled=False, **FOLLOW_RULE
    )
    await _tick(harness, freezer, 130)
    hass.states.async_set(COVER, "opening", {"current_position": 50})
    await harness.settle()
    assert [c.service for c in harness.calls] == ["open_cover", "open_cover"]
    await _set(harness, SOURCE, "off")
    for pos in range(10):
        await _tick(harness, freezer, 2)
        hass.states.async_set(COVER, "opening", {"current_position": 51 + pos})
        await harness.settle()
    closes = [c for c in harness.calls if c.service == "close_cover"]
    assert len(closes) == 1
