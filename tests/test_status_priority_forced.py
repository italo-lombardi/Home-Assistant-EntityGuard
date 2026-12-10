"""Status priority for a forced (Test enforce) cycle on a suppressed rule or
inside the startup grace.

Owner decision (2026-12-10): the card shows what Entity Guard is doing. A force
bypasses suppression and startup grace, so while its verify cycle runs the
status reads `verifying`, not `suppressed` / `starting`. Order: master_disabled
> disabled > enforcing > pending > verifying > starting > error > suppressed >
conditional > cooldown > armed; a sticky error outranks enforcing / pending /
verifying. Automatic actions never coexist with suppression or grace: grace
starts none, and a suppression cancels pending enforcements and drops open
automatic verifies at once (cancelled(suppressed)). The forced cycle's
automatic self-heal is not armed while suppressed or in grace (it would only
show a phantom `pending`).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from homeassistant.core import ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.entity_guard.const import (
    DOMAIN,
    ERROR_THRESHOLD,
    EVENT_CANCELLED,
    EVENT_LOOP_DETECTED,
    EVENT_SUPPRESSED,
    VERIFY_DELAY_SECONDS,
)
from tests import test_verify_lifecycle as _vl
from tests.test_verify_lifecycle import (
    EVENT_ENFORCED,
    EVENT_UNREACHABLE,
    EVENT_VERIFIED,
    TARGET,
    _status_recorder,
    _suppress,
)

harness = _vl.harness  # reuse the real-integration harness fixture

FLAG = "input_boolean.anyone_home"


def _deaf(harness) -> None:
    """light.turn_off returns at once but the target never moves."""

    async def _turn_off(call: ServiceCall) -> None:
        harness.calls.append(call)

    harness.hass.services.async_register("light", "turn_off", _turn_off)


def _status(harness) -> str:
    eid = harness.entity("sensor", "status", harness.rule_entry.entry_id)
    return harness.hass.states.get(eid).state


async def _press(harness) -> None:
    await harness.hass.services.async_call(
        "button", "press", {"entity_id": harness.test_enforce_button}, blocking=True
    )
    await harness.settle()


async def _deadline(harness) -> None:
    async_fire_time_changed(
        harness.hass, dt_util.utcnow() + timedelta(seconds=VERIFY_DELAY_SECONDS + 1)
    )
    await harness.settle()


async def _setup(harness, *, end_grace: bool = True) -> None:
    hass = harness.hass
    hass.states.async_set(FLAG, "on")  # condition FLAG=off is unmet
    hass.states.async_set(TARGET, "on")
    _deaf(harness)
    # delay 30: a (wrongly) armed self-heal would sit visibly in `pending`.
    await harness.setup(
        flags=[{"entity": FLAG, "match_state": "off"}], delay_seconds=30
    )
    if end_grace:
        await harness.end_grace()


async def test_forced_verify_on_suppressed_rule_reads_verifying(harness):
    """Force on a suppressed rule, silent device: the verify window and its
    correctives read `verifying` (not `suppressed`); after the verdict the rule
    is `suppressed` again and no self-heal is armed."""
    await _setup(harness)
    await _suppress(harness)
    assert _status(harness) == "suppressed"
    seen = _status_recorder(harness)
    await _press(harness)
    assert _status(harness) == "verifying"
    await _deadline(harness)  # corrective 1, still not reached
    assert _status(harness) == "verifying"
    await _deadline(harness)  # corrective 2
    assert _status(harness) == "verifying"
    await _deadline(harness)  # exhausted → unreachable
    assert [e["forced"] for e in harness.events[EVENT_UNREACHABLE]] == [True]
    assert _status(harness) == "suppressed"
    window = seen[seen.index("enforcing") : seen.index("suppressed", 1)]
    assert "suppressed" not in window and "verifying" in window
    # The forced cycle's self-heal is not armed while suppressed: no phantom
    # pending, no automatic send inside the suppression.
    assert not harness.engine._pending_enforcements
    calls = len(harness.calls)
    async_fire_time_changed(harness.hass, dt_util.utcnow() + timedelta(seconds=120))
    await harness.settle()
    assert len(harness.calls) == calls
    assert _status(harness) == "suppressed"


async def test_forced_verify_in_startup_grace_reads_verifying(harness):
    """Force inside the startup grace, silent device: the verify window reads
    `verifying` (not `starting`); no self-heal is armed inside the grace."""
    await _setup(harness, end_grace=False)
    assert _status(harness) == "starting"
    await _press(harness)
    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [True]
    assert _status(harness) == "verifying"
    for _ in range(3):
        await _deadline(harness)
    assert harness.events[EVENT_UNREACHABLE]
    assert not harness.engine._pending_enforcements
    assert _status(harness) == "starting"
    calls = len(harness.calls)
    async_fire_time_changed(harness.hass, dt_util.utcnow() + timedelta(seconds=40))
    await harness.settle()
    assert len(harness.calls) == calls  # nothing sent inside the dormant grace


async def test_forced_verify_on_suppressed_rule_verified_then_suppressed(harness):
    """Device obeys on the first corrective: verified, then back to
    `suppressed` (the rule still is)."""
    await _setup(harness)
    await _suppress(harness)
    await _press(harness)
    assert _status(harness) == "verifying"

    async def _obey(call: ServiceCall) -> None:
        harness.calls.append(call)
        harness.hass.states.async_set(TARGET, "off")

    harness.hass.services.async_register("light", "turn_off", _obey)
    await _deadline(harness)
    assert [(v["attempts"], v["forced"]) for v in harness.events[EVENT_VERIFIED]] == [
        (2, True)
    ]
    assert _status(harness) == "suppressed"


# ---------------------------------------------------------------------------
# Owner decision (2026-12-10, option A): suppression drops an open AUTOMATIC
# verify at once (cancelled(suppressed), right after the suppress/loop event),
# so the card goes straight to `suppressed`. A forced cycle keeps running.
# ---------------------------------------------------------------------------

A, B = "light.a", "light.b"


def _order_recorder(harness) -> list[str]:
    seen: list[str] = []
    for ev in (EVENT_SUPPRESSED, EVENT_CANCELLED, EVENT_LOOP_DETECTED):
        harness.hass.bus.async_listen(ev, callback(lambda e, ev=ev: seen.append(ev)))
    return seen


async def test_suppress_drops_open_automatic_verify_at_once(harness):
    """Automatic enforce on a deaf target → verify open → suppress: one
    cancelled(suppressed, forced=false) right after EVENT_SUPPRESSED, status
    `suppressed` immediately, nothing more at the old deadline."""
    hass = harness.hass
    hass.states.async_set(TARGET, "off")
    _deaf(harness)
    await harness.setup()
    await harness.end_grace()
    hass.states.async_set(TARGET, "on")
    await harness.settle()
    assert _status(harness) == "verifying"
    order = _order_recorder(harness)

    await _suppress(harness)

    assert order == [EVENT_SUPPRESSED, EVENT_CANCELLED]
    assert [(c["reason"], c["forced"]) for c in harness.events[EVENT_CANCELLED]] == [
        ("suppressed", False)
    ]
    assert _status(harness) == "suppressed"
    assert not harness.engine._pending_verifications
    await _deadline(harness)
    assert len(harness.events[EVENT_CANCELLED]) == 1
    assert _status(harness) == "suppressed"


async def test_loop_protection_drops_sibling_automatic_verify_at_once(harness):
    """Rate-limit trip on target B while target A's automatic verify is open:
    A's cycle ends cancelled(suppressed) right after EVENT_LOOP_DETECTED and the
    rule reads `suppressed`, not `verifying`."""
    hass = harness.hass
    hass.states.async_set(A, "off")
    hass.states.async_set(B, "off")
    _deaf(harness)
    await harness.setup(target_entities=[A, B], max_enforcements_per_minute=2)
    await harness.end_grace()
    hass.states.async_set(A, "on")  # enforce 1 → A verify open
    await harness.settle()
    hass.states.async_set(B, "on")  # enforce 2 → B verify open
    await harness.settle()
    assert _status(harness) == "verifying"
    order = _order_recorder(harness)

    hass.states.async_set(B, "on", {"again": 1})  # 3rd within 60 s → trip
    await harness.settle()

    assert order[0] == EVENT_LOOP_DETECTED
    assert sorted(
        (c["target_entity_id"], c["reason"], c["forced"])
        for c in harness.events[EVENT_CANCELLED]
    ) == [(A, "suppressed", False), (B, "suppressed", False)]
    assert _status(harness) == "suppressed"
    assert not harness.engine._pending_verifications


async def test_suppress_keeps_forced_verify_running(harness):
    """A forced cycle bypasses suppression: suppress mid-window drops nothing,
    status stays `verifying`."""
    await _setup(harness)
    await _press(harness)
    assert _status(harness) == "verifying"
    await _suppress(harness)
    assert harness.events[EVENT_CANCELLED] == []
    assert _status(harness) == "verifying"
    assert TARGET in harness.engine._pending_verifications


async def test_suppression_end_recheck_judges_target_after_forced_exhaustion(
    harness,
):
    """Conditions MET, rule suppressed, forced press on a deaf target exhausts
    with no self-heal armed; unsuppress → the suppression-end re-check sends one
    automatic (forced:false) enforce."""
    hass = harness.hass
    hass.states.async_set(FLAG, "off")  # condition FLAG=off is met
    hass.states.async_set(TARGET, "on")
    _deaf(harness)
    await harness.setup(flags=[{"entity": FLAG, "match_state": "off"}])
    await harness.end_grace()
    harness.events[EVENT_ENFORCED].clear()  # drop the grace-end re-check
    await _suppress(harness)
    harness.events[EVENT_CANCELLED].clear()  # its automatic cycle, dropped
    await _press(harness)
    for _ in range(3):
        await _deadline(harness)
    assert [e["forced"] for e in harness.events[EVENT_UNREACHABLE]] == [True]
    assert not harness.engine._pending_enforcements
    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [True] * 3

    await harness.hass.services.async_call(
        DOMAIN, "unsuppress", {"rule_id": "verify-lifecycle-uuid"}, blocking=True
    )
    await harness.settle()

    assert [e["forced"] for e in harness.events[EVENT_ENFORCED]] == [True] * 3 + [False]


# ---------------------------------------------------------------------------
# Owner decision (2026-12-10): `enforcing` during the call and `verifying`
# during verification, even over a sticky error; error still outranks pending.
# ---------------------------------------------------------------------------


def _b_fails_a_deaf(harness) -> None:
    async def _turn_off(call: ServiceCall) -> None:
        harness.calls.append(call)
        if call.data.get("entity_id") in (B, [B]):
            raise HomeAssistantError("unreachable")

    harness.hass.services.async_register("light", "turn_off", _turn_off)


async def _drive_b_to_error(harness) -> None:
    for n in range(ERROR_THRESHOLD):
        harness.hass.states.async_set(B, "on", {"n": n})
        await harness.settle()


async def test_open_verify_outranks_sticky_error(harness):
    """A's automatic verify is open when B's third failed call makes the rule
    sticky `error`: status reads `verifying` (EG is checking A); once A's cycle
    ends the sticky `error` shows."""
    hass = harness.hass
    hass.states.async_set(A, "off")
    hass.states.async_set(B, "off")
    _b_fails_a_deaf(harness)
    await harness.setup(target_entities=[A, B])
    await harness.end_grace()
    hass.states.async_set(A, "on")
    await harness.settle()
    assert _status(harness) == "verifying"

    await _drive_b_to_error(harness)

    assert A in harness.engine._pending_verifications
    assert harness.engine._in_error()
    assert _status(harness) == "verifying"
    hass.states.async_set(A, "off")  # A obeys late → verified, no new call
    await harness.settle()
    assert harness.events[EVENT_VERIFIED]
    assert _status(harness) == "error"


async def test_in_flight_call_outranks_sticky_error(harness):
    """Rule in sticky `error`; a new call to A is in flight: status reads
    `enforcing` for the whole call; the success then clears the error."""
    hass = harness.hass
    hass.states.async_set(A, "off")
    hass.states.async_set(B, "off")
    _b_fails_a_deaf(harness)
    await harness.setup(target_entities=[A, B], verify_enabled=False)
    await harness.end_grace()
    await _drive_b_to_error(harness)
    assert _status(harness) == "error"
    entered, release = _vl._gated_turn_off(harness, A)

    hass.states.async_set(A, "on")
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.sleep(0)
    assert A in harness.engine._in_flight
    assert _status(harness) == "enforcing"
    # A repaint mid-call (a sibling event) must not flicker to `error`.
    hass.states.async_set(B, "off")
    await asyncio.sleep(0)
    assert _status(harness) == "enforcing"

    release.set()
    await harness.settle()
    assert _status(harness) == "armed"


async def test_open_verify_outranks_sticky_error_on_condition_repaint(harness):
    """Same order on the conditions-unmet repaint: A's verify open, rule in
    sticky `error`, a condition goes unmet → `verifying` (not `error`) until
    the cycle is judged."""
    hass = harness.hass
    hass.states.async_set(FLAG, "off")  # condition FLAG=off is met
    hass.states.async_set(A, "off")
    hass.states.async_set(B, "off")
    _b_fails_a_deaf(harness)
    await harness.setup(
        target_entities=[A, B], flags=[{"entity": FLAG, "match_state": "off"}]
    )
    await harness.end_grace()
    hass.states.async_set(A, "on")
    await harness.settle()
    await _drive_b_to_error(harness)
    assert harness.engine._in_error()

    hass.states.async_set(FLAG, "on")  # condition now unmet
    await harness.settle()

    assert A in harness.engine._pending_verifications
    assert _status(harness) == "verifying"


async def test_disable_while_call_in_flight_still_cancels_pending_countdown(harness):
    """`enforcing` now shows over `disabled`, but switching the rule off must
    still cancel a pending countdown on another target (keyed on the rule
    being off, not on the derived status)."""
    hass = harness.hass
    hass.states.async_set(A, "off")
    hass.states.async_set(B, "off")
    await harness.setup(target_entities=[A, B], delay_seconds=30)
    await harness.end_grace()
    hass.states.async_set(B, "on")  # → 30 s countdown on B
    await harness.settle()
    assert B in harness.engine._pending_enforcements
    hass.states.async_set(A, "on")
    entered, release = _vl._gated_turn_off(harness, A)
    press = hass.async_create_task(_press(harness))  # force: A first, parks
    await asyncio.wait_for(entered.wait(), 5)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": harness.rule_switch}, blocking=True
    )
    assert _status(harness) == "enforcing"
    assert not harness.engine._pending_enforcements

    release.set()
    await press
    await harness.settle()
