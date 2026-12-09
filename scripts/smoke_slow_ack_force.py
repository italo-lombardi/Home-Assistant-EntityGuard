#!/usr/bin/env python3
"""Smoke test: a target that reports desired DURING a slow service call is
judged at that moment and is never re-commanded by the same cycle.

PROD BUG (2026-12-09, v0.6.0-beta1): "All lights OFF when no one is home"
(verify on, conditions unmet, delay 120). Test enforce sent light.turn_off to
a light group whose blocking call took 7-13 s to return. The lamp reported off
at +0.3 s, but the verify cycle only armed when the call returned, so the ACK
was lost and the card showed enforcing -> conditional -> verifying. An
automation re-lit the lamp mid-call; the late-armed forced cycle then sent a
second turn_off (bypassing the conditions and the delay) and reported
VERIFIED attempts=2.

Shape reproduced here with the switch.eg_smoke_slow_ack fixture, whose
turn_off flips its state first and then holds the blocking call ~8 s:

  1. fixed_state verify rule, trigger on -> target off, delay 120, ONE unmet
     flag (rule sits CONDITIONAL, automatic path gated off).
  2. Press Test enforce (forced). The fixture reports off immediately while
     the call stays parked ~8 s.
  3. At +3 s (call still in flight) the harness turns the switch back on, the
     stand-in for the user's re-light automation.

Hard asserts (all from one WS event capture):
  - exactly ONE switch.turn_off and ONE entity_guard_enforced (no corrective
    re-send);
  - the re-light landed while the call was still in flight;
  - exactly ONE entity_guard_enforced_verified, attempts == 1, fired AFTER
    entity_guard_enforced (verify never precedes the enforce it confirms);
  - no unreachable / cancelled for the rule;
  - the status sensor reads only "enforcing" from the press until
    entity_guard_enforced fires (never "conditional" or "verifying");
  - the switch is still "on" at the end (EG did not turn it off again).
Timing uses the server's time_fired on every event.

Usage: docker exec serene_booth /home/vscode/.local/ha-venv/bin/python3 \
  /workspaces/home-assistant-core/config/smoke_slow_ack_force.py
Exit 0 = all hard assertions green, 1 = a failure.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime

sys.path.insert(0, "/workspaces/home-assistant-core/config")
import smoke_follow as sf  # shared helpers, resolved inside the container
import smoke_verify_enforce as sve  # status_sensor_for

WS = "ws://localhost:8123/api/websocket"
TARGET = "switch.eg_smoke_slow_ack"
FLAG_ENTITY = "input_boolean.ea_ctrl_kitchen_1"  # required "on", forced "off"
RELIGHT_AFTER = 3.0  # call is parked ~8 s, so this lands mid-call
WATCH = 25.0  # > 8 s park + 5 s deadline + margin


def create_rule(token: str, name: str) -> str:
    flow = sf.api(
        token, "POST", "/api/config/config_entries/flow", {"handler": "entity_guard"}
    )
    flow_id = flow["flow_id"]
    result = sf.api(
        token,
        "POST",
        f"/api/config/config_entries/flow/{flow_id}",
        {"rule_name": name, "target_entities": [TARGET], "mode": "fixed_state"},
    )
    while result.get("type") == "form":
        sf.guard_form(result)
        step = result.get("step_id")
        if step == "state":
            payload = {
                "trigger_states": ["on"],
                "target_state": "off",
                "delay_seconds": 120,
            }
        elif step == "extras":
            payload = {"add_flags": True, "verify_enabled": True}
        elif step == "flags":
            payload = {"entity": FLAG_ENTITY, "match_state": "on", "add_another": False}
        else:
            payload = {}
        result = sf.api(
            token, "POST", f"/api/config/config_entries/flow/{flow_id}", payload
        )
    if result.get("type") != "create_entry":
        raise RuntimeError(f"create flow did not finish: {result}")
    entry_id = result["result"]["entry_id"]
    sf.CREATED.append(entry_id)
    return entry_id


def _ts(ev: dict) -> float:
    return datetime.fromisoformat(ev["time_fired"]).timestamp()


async def capture(token: str, status: str, button: str) -> tuple[float, list]:
    """Subscribe to all events, press, re-light mid-call, collect for WATCH s.

    The press runs concurrently (button.press blocks until the slow call
    returns) and every event is stamped with the server's time_fired, so the
    order and offsets are HA's own, not WS receive times."""
    import websockets

    events: list = []
    loop = asyncio.get_event_loop()
    async with websockets.connect(WS, max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(await ws.recv()).get("type") != "auth_ok":
            raise RuntimeError("WS auth failed")
        await ws.send(json.dumps({"id": 1, "type": "subscribe_events"}))
        if not json.loads(await ws.recv()).get("success"):
            raise RuntimeError("subscribe_events failed")

        t0 = time.time()
        press = loop.run_in_executor(
            None,
            lambda: sf.api(
                token, "POST", "/api/services/button/press", {"entity_id": button}
            ),
        )

        async def relight() -> None:
            await asyncio.sleep(RELIGHT_AFTER)
            await loop.run_in_executor(
                None,
                lambda: sf.api(
                    token,
                    "POST",
                    "/api/services/switch/turn_on",
                    {"entity_id": TARGET},
                ),
            )

        rl = asyncio.ensure_future(relight())
        deadline = t0 + WATCH
        while time.time() < deadline:
            try:
                msg = json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=deadline - time.time())
                )
            except asyncio.TimeoutError:
                break
            ev = msg.get("event")
            if not ev:
                continue
            et, data = ev["event_type"], ev["data"]
            if et.startswith("entity_guard_"):
                events.append((_ts(ev), et, data.get("target_entity_id"), data))
            elif et == "call_service" and data.get("domain") == "switch":
                ids = (data.get("service_data") or {}).get("entity_id")
                events.append(
                    (
                        _ts(ev),
                        f"call_service {data.get('service')}",
                        TARGET if TARGET in str(ids) else ids,
                        None,
                    )
                )
            elif et == "state_changed" and data.get("entity_id") in (TARGET, status):
                ns = data.get("new_state") or {}
                events.append((_ts(ev), "state", data["entity_id"], ns.get("state")))
        await rl
        await press
    events.sort(key=lambda e: e[0])
    return t0, events


def main() -> int:
    token = sf.mint_token()
    sf.cleanup(token)
    ok = True
    name = "ea_smoke_slow_ack_force"
    slug = name

    if sf.get_state(token, TARGET).get("state") in (None, "unavailable", "unknown"):
        print(f"FAIL: fixture {TARGET} not loaded (deploy eg_smoke_fixtures.yaml)")
        return 1

    sf.api(token, "POST", f"/api/states/{FLAG_ENTITY}", {"state": "off"})
    sf.api(token, "POST", "/api/services/switch/turn_on", {"entity_id": TARGET})
    sf.wait_for_state(token, TARGET, "on", timeout=10)

    try:
        create_rule(token, name)
        status = sve.status_sensor_for(token, slug)
        cond = sf.wait_for_state(token, status, "conditional", timeout=90)
        sf.check("rule is CONDITIONAL (flag unmet)", cond)
        ok = ok and cond

        t0, events = asyncio.run(capture(token, status, f"button.{slug}_test_enforce"))
        for t, kind, ent, data in events:
            short = (
                data
                if not isinstance(data, dict)
                else {
                    k: data.get(k)
                    for k in ("attempts", "forced", "reason")
                    if k in data
                }
            )
            print(f"  +{t - t0:6.2f}s {kind} {ent or ''} {short}")

        mine = [e for e in events if e[2] == TARGET]
        enforced = [e for e in mine if e[1] == "entity_guard_enforced"]
        verified = [e for e in mine if e[1] == "entity_guard_enforced_verified"]
        bad = [
            e
            for e in mine
            if e[1]
            in ("entity_guard_enforced_unreachable", "entity_guard_enforced_cancelled")
        ]
        relight_t = next((e[0] for e in mine if e[1] == "call_service turn_on"), None)
        offs = [e for e in mine if e[1] == "call_service turn_off"]
        ret_t = enforced[0][0] if enforced else None

        c1 = len(enforced) == 1 and len(offs) == 1
        sf.check(
            "exactly one turn_off + one enforced (no second turn_off)",
            c1,
            f"enforced={len(enforced)} turn_off={len(offs)}",
        )
        c2 = ret_t is not None and relight_t is not None and relight_t < ret_t
        sf.check(
            "re-light landed mid-call (before the call returned)",
            c2,
            f"relight=+{(relight_t - t0) if relight_t else None} "
            f"enforced=+{(ret_t - t0) if ret_t else None}",
        )
        c3 = len(verified) == 1 and verified[0][3].get("attempts") == 1
        sf.check(
            "exactly one verified, attempts=1",
            c3,
            f"{[v[3].get('attempts') for v in verified]}",
        )
        c4 = bool(verified) and ret_t is not None and verified[0][0] >= ret_t
        sf.check("verified fired AFTER enforced", c4)
        c5 = not bad
        sf.check("no unreachable / cancelled", c5, f"{[b[1] for b in bad]}")
        end = ret_t if ret_t is not None else t0 + WATCH
        seq = [
            e[3] for e in events if e[1] == "state" and e[2] == status and e[0] < end
        ]
        c6 = bool(seq) and set(seq) == {"enforcing"}
        sf.check("status only 'enforcing' until enforced fired", c6, f"{seq}")
        final = sf.get_state(token, TARGET).get("state")
        c7 = final == "on"
        sf.check("target still on at end (not re-commanded off)", c7, f"{final}")
        ok = ok and c1 and c2 and c3 and c4 and c5 and c6 and c7
    finally:
        sf.cleanup(token)
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
