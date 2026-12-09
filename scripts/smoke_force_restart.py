#!/usr/bin/env python3
"""Smoke test: rapid double manual-force is latest-wins (restart semantics).

The per-rule test_enforce button has restart semantics: a second press
supersedes the first via a cooperative force_generation counter (latest-wins),
checked at the loop top — NOT asyncio.Task.cancel (which re-opened the PR #70
cancel race). An entity already inside its enforce finishes that idempotent
command; the loop then bails on the next iteration when it sees a newer
generation. Only the winning pass re-arms the suppression timer.

WHAT IS LIVE-FORCEABLE vs UNIT-LOCKED (honest scope):
  The generation counter is internal; the forced enforce is idempotent, so the
  target's END state is identical whether one or two passes ran. What a REST
  client CAN observe — and what this asserts — is the SAFETY envelope:

    1. A multi-target rule, pressed twice in quick succession, drives every
       target to the desired state (the winning pass completes a full fan-out).
    2. The rule lands on a clean LIVE status (armed/cooldown/pending/…), never
       "error" — two interleaved forced passes do not corrupt the state machine
       or raise. This is the regression the cooperative counter protects:
       pre-fix, two passes double-commanded and could flicker/raise.

  The mechanics that only the WINNER re-runs (superseded pass bails at the
  loop-top generation check, in-flight enforce completes idempotent) are
  deterministic and locked by the supersede unit tests in
  tests/test_rule_engine.py — a fake _enforce bumps the generation mid-pass and
  asserts the later targets are skipped. Live, those two outcomes are
  observationally identical to a single clean pass, so this smoke proves the
  envelope, not the counter.

Two ALLOWED light targets (memory: smoke_test_entities) give a real multi-entity
fan-out so a supersede has somewhere to interleave. Zero forbidden devices.

PANIC LEGS (F-030, BEHAVIOR §12): two template fixtures from
eg_smoke_fixtures.yaml — switch.eg_smoke_slow (turn_on holds the blocking call
~4 s) then switch.eg_smoke_second — give a fan-out that panic_stop can land in:
  A. multi-target Test enforce (condition unmet, so only the force acts):
     panic_stop mid fan-out → the slow target finishes, the second is never
     commanded; the rule ends disabled, the hub master off.
  B. queued automatic enforces (both targets drift, the second queues behind
     the first): panic_stop → the queued second enforce re-checks the gates
     and is dropped.
panic_stop is GLOBAL (every rule is disabled + suppressed 60 min, master off).
Each panic leg first seeds a throwaway rule suppressed 120 min, snapshots every
Entity Guard rule's enabled switch and suppression, and restores both (and the
master) in `finally`; the seed must come back at ~120 min, not panic's 60.

Reuses smoke_follow.py + smoke_verify_enforce.py helpers.
Requires the restart-semantics fix deployed to serene_booth.
Usage: docker exec serene_booth python3 \
  /workspaces/home-assistant-core/config/smoke_force_restart.py
Exit 0 = all hard assertions green, 1 = a failure.
"""

from __future__ import annotations

import math
import sys
import threading
import time
from datetime import UTC, datetime

sys.path.insert(0, "/workspaces/home-assistant-core/config")
import smoke_follow as sf  # shared helpers, resolved inside the container
import smoke_verify_enforce as sve  # status_sensor_for / force_state

# Two allowed light targets → a real fan-out for a supersede to interleave in.
TARGETS = [
    "light.living_room_under_cabinet_lights",
    "light.living_room_diffuser",
]
DESIRED = "on"
LIVE = {"armed", "conditional", "enforcing", "pending", "cooldown", "verifying"}


def press(token: str, entity_id: str) -> None:
    sf.api(token, "POST", "/api/services/button/press", {"entity_id": entity_id})


SLOW = "switch.eg_smoke_slow"
SECOND = "switch.eg_smoke_second"
SLOW_B = "input_boolean.eg_smoke_slow_state"
SECOND_B = "input_boolean.eg_smoke_second_state"
FLAG = "sensor.eg_smoke_flag"  # state-only condition fixture (leg A)
MASTER = "switch.entity_guard_hub_master_enabled"
FLOW = "/api/config/config_entries/flow"


def _flow(token: str, rule: dict, answers: dict) -> str:
    """Create-flow driver: `answers` maps step_id → payload ({} = defaults)."""
    flow_id = sf.api(token, "POST", FLOW, {"handler": "entity_guard"})["flow_id"]
    result = sf.api(token, "POST", f"{FLOW}/{flow_id}", rule)
    while result.get("type") == "form":
        sf.guard_form(result)
        step = result.get("step_id", "")
        result = sf.api(token, "POST", f"{FLOW}/{flow_id}", answers.get(step, {}))
    if result.get("type") != "create_entry":
        raise RuntimeError(f"create flow did not finish: {result}")
    entry_id = result["result"]["entry_id"]
    sf.CREATED.append(entry_id)
    return entry_id


def _boolean(token: str, entity_id: str, on: bool) -> None:
    svc = "turn_on" if on else "turn_off"
    sf.api(
        token, "POST", f"/api/services/input_boolean/{svc}", {"entity_id": entity_id}
    )


def _list_rules(token: str) -> list[dict]:
    """list_rules rows: rule_id (UUID), name, enabled, suppressed_until, …"""
    resp = sf.api(
        token, "POST", "/api/services/entity_guard/list_rules?return_response", {}
    )
    return (resp.get("service_response") or {}).get("rules", [])


def _rules(token: str) -> dict:
    """Snapshot before panic_stop: every rule from list_rules (UUID, name,
    enabled, suppressed) plus the enabled switches seen in the state machine.
    sensor.<rule>_rule_id is disabled by default, so the UUID comes from
    list_rules, never from that sensor."""
    switches = [
        s["entity_id"]
        for s in sf.api(token, "GET", "/api/states")
        if s["entity_id"].startswith("switch.")
        and s["entity_id"].endswith("_enabled")
        and s["entity_id"] != MASTER
        and s.get("state") == "on"
    ]
    return {"rules": _list_rules(token), "switches_on": switches}


def _until(rule: dict) -> datetime | None:
    v = rule.get("suppressed_until")
    return datetime.fromisoformat(v) if v else None


def _restore(token: str, snap: dict, master_was: str | None) -> None:
    """Undo panic_stop for every rule that existed before the leg, then check
    it took: each one is back to its enabled flag, and a rule suppressed before
    the leg is back to its original window end (within 90 s); any other rule is
    no longer suppressed."""
    if master_was in ("on", "off"):
        sf.api(
            token,
            "POST",
            f"/api/services/switch/turn_{master_was}",
            {"entity_id": MASTER},
        )
    for eid in snap["switches_on"]:
        try:
            sf.api(token, "POST", "/api/services/switch/turn_on", {"entity_id": eid})
        except Exception as e:
            print(f"  [WARN] re-enable failed for {eid}: {e}")
    # panic_stop overwrites every window with now+60 min (it assigns, doesn't
    # max), so a rule that was already suppressed must be re-suppressed for its
    # remaining time. A loop-protection suppression can't be restored as such:
    # re-suppressing makes it a manual one (same end time, reason lost).
    for r in snap["rules"]:
        until = _until(r)
        left = (until - datetime.now(UTC)).total_seconds() if until else 0
        try:
            if left > 0:
                sf.api(
                    token,
                    "POST",
                    "/api/services/entity_guard/suppress",
                    {
                        "rule_id": r["rule_id"],
                        "duration_minutes": min(1440, max(1, math.ceil(left / 60))),
                    },
                )
            else:
                sf.api(
                    token,
                    "POST",
                    "/api/services/entity_guard/unsuppress",
                    {"rule_id": r["rule_id"]},
                )
        except Exception as e:
            sf.check(f"restore: {r['name']} suppression call", False, str(e))
    time.sleep(1)
    now = {r["rule_id"]: r for r in _list_rules(token)}
    for r in snap["rules"]:
        cur = now.get(r["rule_id"], {})
        sf.check(
            f"restore: {r['name']} enabled flag back to {r['enabled']}",
            cur.get("enabled") == r["enabled"],
            f"enabled={cur.get('enabled')}",
        )
        until = _until(r)
        if until is None or until <= datetime.now(UTC):
            sf.check(
                f"restore: {r['name']} not left suppressed",
                cur.get("suppressed_until") is None,
                f"suppressed_until={cur.get('suppressed_until')}",
            )
        else:
            got = _until(cur)
            sf.check(
                f"restore: {r['name']} suppression window back to its original end",
                got is not None and abs((got - until).total_seconds()) <= 90,
                f"suppressed_until={cur.get('suppressed_until')} "
                f"snapshot={r['suppressed_until']}",
            )


def _seed_suppressed(token: str, leg: str) -> str:
    """Throwaway rule suppressed 120 min, so every panic leg has a pre-suppressed
    rule whose window _restore must bring back (~120, not panic's 60). Returns
    its entry_id. Suppressed right after create, before startup grace ends, so it
    never enforces on the light."""
    name = f"EG Smoke Panic PreSup {leg} {int(time.time())}"
    entry = _flow(
        token,
        {"rule_name": name, "target_entities": [TARGETS[1]], "mode": "fixed_state"},
        {
            "state": {
                "trigger_states": ["off"],
                "target_state": "on",
                "delay_seconds": 0,
            }
        },
    )
    try:
        for _ in range(20):
            rule = next((r for r in _list_rules(token) if r["name"] == name), None)
            if rule:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"seed rule {name} never appeared in list_rules")
        sf.api(
            token,
            "POST",
            "/api/services/entity_guard/suppress",
            {"rule_id": rule["rule_id"], "duration_minutes": 120},
        )
    except Exception:
        # The leg's `finally` never runs for a seed that failed here: drop it now.
        sf.api(token, "DELETE", f"/api/config/config_entries/entry/{entry}")
        sf.CREATED.remove(entry)
        raise
    return entry


def _panic_case(token: str, leg: str, forced: bool) -> bool:
    """One panic_stop-mid-fan-out case. Returns True when green."""
    ok = True
    seed = _seed_suppressed(token, leg)
    snap = _rules(token)
    master_was = sf.get_state(token, MASTER).get("state")
    rule_name = f"EG Smoke Panic {leg} {int(time.time())}"
    name = rule_name.lower().replace(" ", "_").replace("-", "_")  # object id
    _boolean(token, SLOW_B, True)
    _boolean(token, SECOND_B, True)
    sf.set_state(token, FLAG, "off")
    answers = {
        "state": {"trigger_states": ["off"], "target_state": "on", "delay_seconds": 0},
        "extras": {"verify_enabled": False, "add_flags": forced},
        "flags": {"entity": FLAG, "match_state": "on", "add_another": False},
    }
    entry = _flow(
        token,
        {
            "rule_name": rule_name,
            "target_entities": [SLOW, SECOND],
            "mode": "fixed_state",
        },
        answers,
    )
    try:
        sf.check(
            f"{leg}: rule armed",
            sf.wait_for_armed(token, "fixed_state", [SLOW, SECOND]),
        )
        if forced:
            # Condition unmet → only the force acts; both targets off first.
            _boolean(token, SLOW_B, False)
            _boolean(token, SECOND_B, False)
            time.sleep(2)
            # button/press blocks until the whole forced fan-out ends: fire it
            # from a thread so panic_stop lands inside the slow turn_on.
            presser = threading.Thread(
                target=press, args=(token, f"button.{name}_test_enforce"), daemon=True
            )
            presser.start()
        else:
            # Both drift; the second enforce queues behind the slow first one.
            _boolean(token, SLOW_B, False)
            time.sleep(0.3)
            _boolean(token, SECOND_B, False)
        time.sleep(1.5)  # inside the slow target's ~4 s turn_on
        sf.api(token, "POST", "/api/services/entity_guard/panic_stop", {})
        time.sleep(8)  # slow call finishes; a wrongly queued second would land
        if forced:
            presser.join(timeout=10)
        slow = sf.get_state(token, SLOW_B).get("state")
        second = sf.get_state(token, SECOND_B).get("state")
        rule_on = sf.get_state(token, f"switch.{name}_enabled").get("state")
        status = sf.get_state(token, f"sensor.{name}_status").get("state")
        master = sf.get_state(token, MASTER).get("state")
        checks = [
            (f"{leg}: target being commanded finishes (slow on)", slow == "on", slow),
            (
                f"{leg}: queued target NOT commanded (second off)",
                second == "off",
                second,
            ),
            (f"{leg}: rule disabled by panic_stop", rule_on == "off", rule_on),
            (
                f"{leg}: status `master_disabled` after panic (BEHAVIOR §12)",
                status == "master_disabled",
                status,
            ),
            (f"{leg}: hub master off", master == "off", master),
        ]
        # Documented sequence: master back on → the rule reads `disabled`.
        sf.api(token, "POST", "/api/services/switch/turn_on", {"entity_id": MASTER})
        status_on = None
        for _ in range(20):
            status_on = sf.get_state(token, f"sensor.{name}_status").get("state")
            if status_on == "disabled":
                break
            time.sleep(0.5)
        checks.append(
            (
                f"{leg}: master back on → status `disabled`",
                status_on == "disabled",
                status_on,
            )
        )
        for label, cond, got in checks:
            sf.check(label, cond, f"got={got}")
            ok = ok and cond
    finally:
        _restore(token, snap, master_was)
        for eid in (entry, seed):
            try:
                sf.api(token, "DELETE", f"/api/config/config_entries/entry/{eid}")
                sf.CREATED.remove(eid)
            except Exception as e:
                print(f"  [WARN] delete failed for {eid}: {e}")
        _boolean(token, SLOW_B, False)
        _boolean(token, SECOND_B, False)
    return ok


def main() -> int:
    token = sf.mint_token()
    sf.cleanup(token)  # clear orphan EG rules from prior runs

    ok = True
    name = "ea_smoke_force_restart"
    slug = name

    entry = sf.create_fixed_state_rule(
        token,
        name,
        TARGETS,
        target_state=DESIRED,
        trigger_states=["off"],  # exclude target_state (target_in_triggers)
    )
    sf.check("multi-target force rule created", bool(entry))
    ok = ok and bool(entry)

    status = sve.status_sensor_for(token, slug)
    armed = sf.wait_for_armed(token, "fixed_state", TARGETS)
    sf.check("rule armed", armed)
    ok = ok and armed

    # Drive BOTH targets off so the forced pass has real work (turn each on).
    for t in TARGETS:
        sve.force_state(token, t, "off")
    time.sleep(1)

    # Two presses in quick succession → 2nd supersedes 1st (latest-wins).
    button = f"button.{slug}_test_enforce"
    press(token, button)
    press(token, button)

    # The winning pass must complete a full fan-out: every target reaches DESIRED.
    deadline = time.time() + 25
    reached = {t: False for t in TARGETS}
    while time.time() < deadline and not all(reached.values()):
        for t in TARGETS:
            if not reached[t] and sf.get_state(token, t).get("state") == DESIRED:
                reached[t] = True
        if not all(reached.values()):
            time.sleep(1)
    for t in TARGETS:
        sf.check(f"target {t} driven to {DESIRED} after double-force", reached[t])
        ok = ok and reached[t]

    # The state machine must stay clean — two interleaved forced passes never
    # corrupt it into "error". Settle, then read the status once.
    time.sleep(3)
    sstate = sf.get_state(token, status).get("state")
    clean = sstate in LIVE
    sf.check(
        "rule lands on a live status, not error, after double-force",
        clean,
        f"status={sstate}",
    )
    ok = ok and clean

    sf.cleanup(token)
    sf.CREATED.clear()

    # --- panic_stop mid fan-out (F-030 / BEHAVIOR §12) ----------------------
    if not sf.get_state(token, SLOW):
        sf.check("panic fixtures loaded (eg_smoke_fixtures.yaml)", False)
        ok = False
    else:
        try:
            for leg, forced in (("A-force", True), ("B-queued", False)):
                ok = _panic_case(token, leg, forced) and ok
        finally:
            sf.api(token, "DELETE", f"/api/states/{FLAG}")
    # _restore's checks feed sf.FAILS only, not `ok`: fold them in.
    ok = ok and not sf.FAILS
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
