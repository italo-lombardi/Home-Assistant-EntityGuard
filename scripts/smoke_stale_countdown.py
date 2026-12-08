#!/usr/bin/env python3
"""Smoke test: stale countdown clears when entity returns to compliant state.

Verifies that when one entity in a multi-target rule turns compliant while
another is still pending, its entry is removed from pending_enforcement_due
AND the sensor broadcasts the updated dict so the card stops showing its
countdown.

Strategy: enable Multi-Target Fan Guard, set delay=10s, inject both fans as
'on' (non-compliant), confirm both appear in pending_enforcement_due, then
set one fan to 'off' (compliant) and confirm it is removed from the dict
while the other remains.

Leg 2 (B-3 / F-010): debounce cooldown re-check. Delay 0, verify off,
debounce on (20 s). FAN_A drifts on -> enforced once (cooldown starts); a drift
inside the cooldown is NOT enforced; when the cooldown ends EG re-checks and
re-enforces exactly once. The script plays the device (sets 'off' after each
enforcement), so the next cooldown ends with the target compliant and must NOT
enforce. Enforcements are counted on the rule's enforcements_total sensor.

Usage: docker exec serene_booth python3 /tmp/smoke_stale_countdown.py
Exit 0 = pass, 1 = fail.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = "http://localhost:8123"
AUTH_STORE = "/workspaces/home-assistant-core/config/.storage/auth"

RULE_SWITCH = "switch.multi_target_fan_guard_enabled"
RULE_DELAY = "number.multi_target_fan_guard_delay_seconds"
STATUS_SENSOR = "sensor.multi_target_fan_guard_status"
ENFORCE_TOTAL = "sensor.multi_target_fan_guard_enforcements_total"
DEBOUNCE_SWITCH = "switch.multi_target_fan_guard_debounce_enabled"
DEBOUNCE_SECONDS = "number.multi_target_fan_guard_debounce_seconds"
VERIFY_SWITCH = "switch.multi_target_fan_guard_verify_enforcement_worked"
DEBOUNCE_WINDOW = 20
# Startup grace after an entry reload: 60 s default (5 s if HA runs with
# EG_STARTUP_GRACE_SECONDS=5) + margin.
GRACE_TIMEOUT = 90
FAN_A = "fan.bedroom_fan"
FAN_B = "fan.living_room_fan"


def mint_token() -> str:
    import jwt

    data = json.load(open(AUTH_STORE))["data"]
    rt = next(t for t in data["refresh_tokens"] if t.get("token_type") == "normal")
    now = int(time.time())
    return jwt.encode(
        {"iss": rt["id"], "iat": now, "exp": now + 1800},
        rt["jwt_key"],
        algorithm="HS256",
    )


def api(token: str, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"{BASE}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {path}: {e.read().decode()}") from e


def get_state(token: str, entity_id: str) -> dict:
    return api(token, "GET", f"/api/states/{entity_id}")


def set_state(
    token: str, entity_id: str, new_state: str, attributes: dict | None = None
) -> None:
    body: dict = {"state": new_state}
    if attributes:
        body["attributes"] = attributes
    api(token, "POST", f"/api/states/{entity_id}", body)


def set_number(token: str, entity_id: str, value: float) -> None:
    api(
        token,
        "POST",
        "/api/services/number/set_value",
        {"entity_id": entity_id, "value": value},
    )


def call_service(token: str, domain: str, service: str, data: dict) -> None:
    api(token, "POST", f"/api/services/{domain}/{service}", data)


def check(label: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}" + (f": {detail}" if detail else ""))
        sys.exit(1)


def enforce_total(token: str) -> int:
    return int(float(get_state(token, ENFORCE_TOTAL)["state"]))


def wait_total(token: str, want: int, timeout: float = 5.0) -> int:
    """Poll until the enforcement total reaches `want` (or timeout); return it."""
    deadline = time.time() + timeout
    got = enforce_total(token)
    while got < want and time.time() < deadline:
        time.sleep(0.25)
        got = enforce_total(token)
    return got


def wait_out_of_grace(token: str, timeout: float = GRACE_TIMEOUT) -> str:
    """Wait for a switch-triggered entry reload to finish its startup grace.

    The reload may land a moment after the service call returns, so first give
    'starting' up to 3 s to appear, then poll until the rule leaves it. Returns
    the status it settled on.
    """
    deadline = time.time() + 3
    status = get_state(token, STATUS_SENSOR)["state"]
    while status != "starting" and time.time() < deadline:
        time.sleep(0.25)
        status = get_state(token, STATUS_SENSOR)["state"]
    deadline = time.time() + timeout
    while status == "starting" and time.time() < deadline:
        time.sleep(0.5)
        status = get_state(token, STATUS_SENSOR)["state"]
    return status


def cooldown_left(token: str, entity_id: str) -> float:
    """Seconds until entity_id's cooldown ends (from the status sensor attr)."""
    from datetime import datetime

    ends = get_state(token, STATUS_SENSOR)["attributes"].get("cooldown_ends", {})
    end = ends.get(entity_id)
    if end is None:
        return 0.0
    return max(0.0, datetime.fromisoformat(end).timestamp() - time.time())


def debounce_recheck_leg(token: str) -> None:
    """B-3: drift inside the cooldown is re-enforced once at cooldown end; a
    target compliant at cooldown end is not enforced."""
    print("\n=== Leg 2: debounce cooldown re-check (B-3) ===\n")
    orig = {
        e: get_state(token, e)["state"]
        for e in (RULE_SWITCH, DEBOUNCE_SWITCH, VERIFY_SWITCH)
    }
    orig_delay = float(get_state(token, RULE_DELAY)["state"])
    orig_debounce = float(get_state(token, DEBOUNCE_SECONDS)["state"])
    print(f"  Rule initially: {orig}, delay={orig_delay}s, debounce={orig_debounce}s")

    try:
        set_state(token, FAN_A, "off")
        set_state(token, FAN_B, "off")
        call_service(token, "switch", "turn_off", {"entity_id": VERIFY_SWITCH})
        wait_out_of_grace(token)  # verify toggle reloads the rule
        call_service(token, "switch", "turn_on", {"entity_id": RULE_SWITCH})
        call_service(token, "switch", "turn_on", {"entity_id": DEBOUNCE_SWITCH})
        wait_out_of_grace(token)  # in case the debounce toggle reloaded too
        set_number(token, RULE_DELAY, 0)  # sliders apply live, no reload
        set_number(token, DEBOUNCE_SECONDS, DEBOUNCE_WINDOW)
        status = wait_out_of_grace(token)
        check("Rule status is armed", status == "armed", f"got '{status}'")

        base = enforce_total(token)
        print(f"\nStep 1: {FAN_A} drifts on -> enforced, cooldown starts")
        set_state(token, FAN_A, "on")
        got = wait_total(token, base + 1)
        check("Drift enforced once", got == base + 1, f"total {base} -> {got}")
        set_state(token, FAN_A, "off")  # play the device
        time.sleep(1)
        left = cooldown_left(token, FAN_A)
        check(f"{FAN_A} in cooldown", left > 5, f"{left:.1f}s left")

        print(f"\nStep 2: {FAN_A} drifts on INSIDE the cooldown -> not enforced")
        set_state(token, FAN_A, "on")
        time.sleep(2)
        got = enforce_total(token)
        check("Drift inside cooldown not enforced", got == base + 1, f"total {got}")

        print("\nStep 3: cooldown ends -> re-checked, re-enforced exactly once")
        got = wait_total(token, base + 2, timeout=cooldown_left(token, FAN_A) + 10)
        check("Re-enforced at cooldown end", got == base + 2, f"total {base} -> {got}")
        time.sleep(2)  # settle: a duplicate re-check would land in this window
        got = enforce_total(token)
        check(
            "Re-enforced exactly once at cooldown end",
            got == base + 2,
            f"total {base} -> {got}",
        )
        set_state(token, FAN_A, "off")  # play the device: compliant from here on

        print("\nStep 4: next cooldown ends with target compliant -> no enforce")
        time.sleep(1)
        time.sleep(cooldown_left(token, FAN_A) + 3)
        got = enforce_total(token)
        check("Compliant at cooldown end not enforced", got == base + 2, f"total {got}")
        status = get_state(token, STATUS_SENSOR)["state"]
        check("Rule back to armed", status == "armed", f"got '{status}'")

        print("\n=== Leg 2 PASSED — cooldown-end re-check confirmed ===")

    finally:
        print("\nCleanup (leg 2): restore original state")
        set_state(token, FAN_A, "off")
        set_state(token, FAN_B, "off")
        set_number(token, RULE_DELAY, orig_delay)
        set_number(token, DEBOUNCE_SECONDS, orig_debounce)
        time.sleep(3)  # let the coalesced number writes land before switches
        for e, st in orig.items():
            call_service(
                token,
                "switch",
                "turn_on" if st == "on" else "turn_off",
                {"entity_id": e},
            )
            time.sleep(1)
        print("Cleanup done.")


def main() -> None:
    print("=== Smoke test: stale countdown clears on compliant entity ===\n")

    token = mint_token()
    print("Authenticated OK")

    orig_switch = get_state(token, RULE_SWITCH)["state"]
    orig_delay = float(get_state(token, RULE_DELAY)["state"])
    print(f"  Rule initially: enabled={orig_switch}, delay={orig_delay}s\n")

    try:
        # Step 1: compliant baseline
        print("Step 1: set fans to off (compliant baseline)")
        set_state(token, FAN_A, "off")
        set_state(token, FAN_B, "off")
        time.sleep(1)

        # Step 2: enable rule + set delay=10s
        print("Step 2: enable rule and set delay=10s")
        call_service(token, "switch", "turn_on", {"entity_id": RULE_SWITCH})
        time.sleep(2)
        set_number(token, RULE_DELAY, 10)
        time.sleep(5)

        status_before = get_state(token, STATUS_SENSOR)["state"]
        print(f"  Rule status after enable: {status_before}")
        check(
            "Rule status is armed", status_before == "armed", f"got '{status_before}'"
        )

        # Step 3: both fans non-compliant
        print("\nStep 3: set both fans to on (non-compliant)")
        set_state(token, FAN_A, "on")
        time.sleep(0.3)
        set_state(token, FAN_B, "on")
        time.sleep(2)

        sensor = get_state(token, STATUS_SENSOR)
        due = sensor.get("attributes", {}).get("pending_enforcement_due", {})
        print(f"  Rule status: {sensor['state']}")
        print(f"  pending_enforcement_due keys: {list(due.keys())}")
        check("Rule status is pending", sensor["state"] == "pending", sensor["state"])
        check(
            f"{FAN_A} in pending_enforcement_due",
            FAN_A in due,
            f"keys: {list(due.keys())}",
        )
        check(
            f"{FAN_B} in pending_enforcement_due",
            FAN_B in due,
            f"keys: {list(due.keys())}",
        )

        # Step 4: FAN_A turns compliant
        print(f"\nStep 4: set {FAN_A} to off (compliant)")
        set_state(token, FAN_A, "off")
        time.sleep(2)

        sensor2 = get_state(token, STATUS_SENSOR)
        due2 = sensor2.get("attributes", {}).get("pending_enforcement_due", {})
        print(f"  Rule status: {sensor2['state']}")
        print(f"  pending_enforcement_due keys: {list(due2.keys())}")

        check(
            "Rule stays pending (FAN_B still non-compliant)",
            sensor2["state"] == "pending",
            f"got '{sensor2['state']}'",
        )
        check(
            f"{FAN_A} removed from pending_enforcement_due",
            FAN_A not in due2,
            f"still present — stale countdown bug NOT fixed. keys: {list(due2.keys())}",
        )
        check(
            f"{FAN_B} still in pending_enforcement_due",
            FAN_B in due2,
            f"keys: {list(due2.keys())}",
        )

        print("\n=== All checks PASSED — stale countdown fix confirmed ===")
        print(f"{FAN_A} countdown clears as soon as it turns compliant.")
        print(f"{FAN_B} countdown remains independently.")

    finally:
        print("\nCleanup: restore original state")
        set_state(token, FAN_A, "off")
        set_state(token, FAN_B, "off")
        set_number(token, RULE_DELAY, orig_delay)
        time.sleep(1)
        if orig_switch == "off":
            call_service(token, "switch", "turn_off", {"entity_id": RULE_SWITCH})
        time.sleep(1)
        print("Cleanup done.")

    debounce_recheck_leg(token)


if __name__ == "__main__":
    main()
