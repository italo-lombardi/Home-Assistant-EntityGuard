"""Live smoke for F-008 (WON'T FIX): a chatty-but-non-compliant verify target.

Locks the DOCUMENTED behaviour of a target that ignores EG's command but keeps
emitting state_changed events (attribute-only updates while still violating):

  A. rate limit OFF (max_enforcements_per_minute = 0): every chatter event
     resets the per-cycle verify attempt counter, so the cycle never exhausts →
     NO `unreachable` (sensor never pulses, no unreachable_after_retries
     outcome), no suppression, and EG keeps commanding the target (the
     "Enforcements today" counter keeps climbing).
  B. rate limit ON (10/min): the counted reactive re-enforces trip loop
     protection (loop_detected cause=rate_limit) → the rule ends SUPPRESSED
     with suppression_reason `loop_protection` — still never `unreachable`.

Unit-locked by tests/test_verify_lifecycle.py::test_chatter_* (real state
listener). This smoke proves the same over a running HA.

Target is the deterministic silent-ignore fixture switch.eg_smoke_silent_ignore
(scripts/eg_smoke_fixtures.yaml): it ACKs turn_on/turn_off and never changes
state. Chatter is a raw /api/states injection of the still-violating "off" state
with a changing attribute — it never commands any physical device. Cleanup
deletes the rule and repaints the fixture "off".

Run inside the container (do NOT run against a production HA):
  docker cp scripts/smoke_verify_chatter.py \
    serene_booth:/workspaces/home-assistant-core/config/smoke_verify_chatter.py
  docker exec serene_booth /home/vscode/.local/ha-venv/bin/python \
    /workspaces/home-assistant-core/config/smoke_verify_chatter.py
Exit 0 = all hard assertions green, 1 = a failure.
"""

from __future__ import annotations

import sys
import time

sys.path.insert(0, "/workspaces/home-assistant-core/config")
import smoke_follow as sf  # shared helpers, resolved inside the container
import smoke_verify_enforce as sv  # reuse create_verify_rule_on + status wait

TARGET = sv.SILENT_TARGET
CHATTER_EVERY_S = 2  # < VERIFY_DELAY_SECONDS (5) so every deadline sees a reset


def set_rate_limit_via_options(token: str, entry_id: str, limit: int) -> None:
    """Options flow → edit_advanced: verify stays ON, rate limit on/off."""
    flow = sf.api(
        token, "POST", "/api/config/config_entries/options/flow", {"handler": entry_id}
    )
    flow_id = flow["flow_id"]
    result = sf.api(
        token,
        "POST",
        f"/api/config/config_entries/options/flow/{flow_id}",
        {"next_step_id": "edit_advanced"},
    )
    sf.guard_form(result)
    result = sf.api(
        token,
        "POST",
        f"/api/config/config_entries/options/flow/{flow_id}",
        {
            "debounce_enabled": False,
            "debounce_seconds": 0,
            "rate_limit_enabled": limit > 0,
            "max_enforcements_per_minute": max(limit, 1),
            "verify_enabled": True,
        },
    )
    if result.get("type") != "create_entry":
        raise RuntimeError(f"options flow did not finish: {result}")


def _int_state(token: str, eid: str) -> int:
    try:
        return int(float(sf.get_state(token, eid).get("state")))
    except (TypeError, ValueError):
        return -1


def main() -> int:
    token = sf.mint_token()
    sf.cleanup(token)

    name = "ea_smoke_verify_chatter"
    slug = name
    status_eid = f"sensor.{slug}_status"
    today_eid = f"sensor.{slug}_enforcements_today"
    unreachable_eid = f"binary_sensor.{slug}_recently_enforced_unreachable"
    tick = 0

    entry_id = sv.create_verify_rule_on(
        token, name, [TARGET], ["off"], "on", verify=True
    )
    sf.check("verify-enabled rule created", bool(entry_id))
    try:
        # --- Leg A: rate limit OFF → retries forever, never unreachable ----------
        set_rate_limit_via_options(token, entry_id, 0)  # reloads → grace restarts
        sv.status_sensor_for(token, slug)
        sf.check(
            "rule left startup grace (armed, leg A)",
            sf.wait_for_armed(token, "fixed_state", [TARGET]),
        )
        # Rule: trigger 'off' → drive 'on' (same orientation as the sibling
        # exhaustion smokes: the fixture's own template state is 'off', so it can
        # never accidentally paint the desired state). Paint 'off' so EG enforces
        # turn_on; the fixture ignores it. Then chatter the still-violating 'off'.
        sf.api(token, "POST", f"/api/states/{TARGET}", {"state": "off"})
        time.sleep(3)
        start = _int_state(token, today_eid)
        saw_unreachable = False
        deadline = time.time() + 45
        while time.time() < deadline:
            tick += 1
            sf.api(
                token,
                "POST",
                f"/api/states/{TARGET}",
                {"state": "off", "attributes": {"eg_smoke_chatter": tick}},
            )
            if sf.get_state(token, unreachable_eid).get("state") == "on":
                saw_unreachable = True
            time.sleep(CHATTER_EVERY_S)
        st = sf.get_state(token, status_eid)
        attrs = st.get("attributes") or {}
        outcome = (attrs.get("target_outcomes") or {}).get(TARGET, {})
        end = _int_state(token, today_eid)
        sf.check("leg A: unreachable sensor never pulsed", not saw_unreachable)
        sf.check(
            "leg A: no unreachable_after_retries outcome",
            outcome.get("reason") != "unreachable_after_retries",
            str(outcome),
        )
        sf.check(
            "leg A: rule not suppressed (no loop protection at limit 0)",
            st.get("state") != "suppressed",
            st.get("state", ""),
        )
        sf.check(
            "leg A: EG kept commanding (enforcements today climbed)",
            end > start >= 0,
            f"{start} -> {end}",
        )

        # --- Leg B: rate limit 10/min → loop_detected(rate_limit) --------------
        set_rate_limit_via_options(token, entry_id, 10)
        sv.status_sensor_for(token, slug)
        # Leg A's enforcements are still inside the persisted 60 s rate window,
        # so the grace-end sweep would trip the 10/min limit at once (armed for a
        # few ms, then suppressed). Clear History empties the window: leg B then
        # measures its own chatter. Reload is done, grace is still running.
        sf.api(
            token,
            "POST",
            "/api/services/entity_guard/clear_history",
            {"rule_id": name},
        )
        sf.check(
            "rule left startup grace (armed, leg B)",
            sf.wait_for_armed(token, "fixed_state", [TARGET]),
        )
        sf.api(token, "POST", f"/api/states/{TARGET}", {"state": "off"})
        saw_unreachable = False
        suppressed_reason = None
        deadline = time.time() + 75
        while time.time() < deadline:
            tick += 1
            sf.api(
                token,
                "POST",
                f"/api/states/{TARGET}",
                {"state": "off", "attributes": {"eg_smoke_chatter": tick}},
            )
            if sf.get_state(token, unreachable_eid).get("state") == "on":
                saw_unreachable = True
            st = sf.get_state(token, status_eid)
            if st.get("state") == "suppressed":
                suppressed_reason = (st.get("attributes") or {}).get(
                    "suppression_reason"
                )
                break
            time.sleep(CHATTER_EVERY_S)
        sf.check(
            "leg B: loop protection tripped by the rate limit",
            # loop_detected(cause=rate_limit) maps to suppression_reason
            # "loop_protection"; the dead-device kill-switch would be
            # "unreachable_loop" (must NOT happen here).
            suppressed_reason == "loop_protection",
            str(suppressed_reason),
        )
        sf.check("leg B: unreachable sensor never pulsed", not saw_unreachable)
    finally:
        # Drop the rule (also ends the suppression) and repaint the fixture on
        # pass, fail or exception — a leftover rule makes the next run's create
        # step fail on the name collision (400).
        sf.cleanup(token)
        sf.api(token, "POST", f"/api/states/{TARGET}", {"state": "off"})
    if sf.FAILS:
        print(f"\nFAILED: {sf.FAILS}")
        return 1
    print("\nALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
