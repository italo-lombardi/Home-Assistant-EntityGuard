"""Status priority for a forced (Test enforce) cycle on a suppressed rule or
inside the startup grace.

Owner decision (2026-12-10): the card shows what Entity Guard is doing. A force
bypasses suppression and startup grace, so while its verify cycle runs the
status reads `verifying`, not `suppressed` / `starting`. Order: master_disabled
> disabled > enforcing > pending > verifying > starting > error > suppressed >
conditional > cooldown > armed; a sticky error outranks enforcing / pending /
verifying. Automatic actions never coexist with suppression or grace, so their
display is unchanged. The forced cycle's automatic self-heal is not armed while
suppressed or in grace (it would only show a phantom `pending`).
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import ServiceCall
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.entity_guard.const import VERIFY_DELAY_SECONDS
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
