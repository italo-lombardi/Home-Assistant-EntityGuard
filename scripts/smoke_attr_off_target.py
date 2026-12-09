#!/usr/bin/env python3
"""Smoke test: a numeric attribute rule (Follow or fixed) never powers an OFF
light on, and acts again once the light is on.

Legs (allowed smoke lights only):
  A  Follow brightness: source brightness moves while TARGET is off → target
     stays off. Turn TARGET on → its brightness converges to the source's.
  B  Fixed brightness (gt 0 → 100): TARGET off → the rule leaves it off on
     its own; press Test enforce → Force sends like a normal enforcement
     (conditions bypassed) → target switched on.
  C  Follow brightness from a level: 0 switches TARGET off (Entity Guard's own
     write), a rise turns it back on; once a person switches it off, it stays off.

Usage: docker exec serene_booth python3 /tmp/eg_scripts/smoke_attr_off_target.py
Exit 0 = pass, 1 = fail.
"""

from __future__ import annotations

import sys
import time

sys.path.insert(0, "/workspaces/home-assistant-core/config")
import smoke_follow as sf  # shared helpers, resolved inside the container

SOURCE = "light.living_room_diffuser"  # allowed; supplies brightness
TARGET = "light.living_room_under_cabinet_lights"  # allowed; kept OFF
MASTER = "switch.entity_guard_hub_master_enabled"
LEVEL = "sensor.eg_smoke_level"  # state-only fixture (no device), leg C source


def _light(token: str, entity_id: str, on: bool, **data) -> None:
    svc = "turn_on" if on else "turn_off"
    sf.api(
        token, "POST", f"/api/services/light/{svc}", {"entity_id": entity_id, **data}
    )


def _status_entity(token: str, mode: str) -> str | None:
    for s in sf.api(token, "GET", "/api/states"):
        a = s.get("attributes", {})
        if (
            s["entity_id"].endswith("_status")
            and a.get("mode") == mode
            and a.get("target_entities") == [TARGET]
        ):
            return s["entity_id"]
    return None


def _delete(token: str, entry_id: str) -> None:
    sf.api(token, "DELETE", f"/api/config/config_entries/entry/{entry_id}")
    sf.CREATED.remove(entry_id)


def main() -> int:
    token = sf.mint_token()
    master_was = sf.get_state(token, MASTER).get("state")
    if master_was != "on":
        sf.api(token, "POST", "/api/services/switch/turn_on", {"entity_id": MASTER})
        time.sleep(2)
    run = str(int(time.time()))
    # Restore the real lights to how we found them.
    was = {e: sf.get_state(token, e) for e in (SOURCE, TARGET)}
    try:
        # --- Leg A: Follow brightness -------------------------------------
        _light(token, SOURCE, True, brightness=120)
        _light(token, TARGET, False)
        time.sleep(2)
        entry = sf.create_dynamic_attribute_rule(
            token,
            f"EG Smoke OffTarget A {run}",
            SOURCE,
            [TARGET],
            target_attribute="brightness",
            value_from="attribute",
            source_attribute="brightness",
        )
        sf.check("A armed", sf.wait_for_armed(token, "dynamic_attribute", [TARGET]))
        _light(token, TARGET, False)
        time.sleep(2)
        _light(token, SOURCE, True, brightness=200)
        time.sleep(6)  # ample time for a (wrong) enforce
        st = sf.get_state(token, TARGET).get("state")
        sf.check(
            "A: off target stays off while source moves", st == "off", f"target={st}"
        )
        status = _status_entity(token, "dynamic_attribute")
        comp = (
            sf.get_state(token, status).get("attributes", {}).get("target_compliance")
            if status
            else None
        )
        sf.check(
            "A: compliance null while off", comp == {TARGET: None}, f"compliance={comp}"
        )
        _light(token, TARGET, True, brightness=40)
        src_b = sf.get_state(token, SOURCE).get("attributes", {}).get("brightness")
        ok = sf.wait_for_attr(token, TARGET, "brightness", src_b, timeout=20)
        got = sf.get_state(token, TARGET).get("attributes", {}).get("brightness")
        sf.check(
            "A: once on, target follows source brightness",
            ok,
            f"want={src_b} got={got}",
        )
        _delete(token, entry)

        # --- Leg B: fixed brightness, forced press on off light -----------
        _light(token, TARGET, False)
        time.sleep(2)
        name = f"EG Smoke OffTarget B {run}"
        entry = sf.create_fixed_attribute_rule(token, name, [TARGET], "brightness", 100)
        sf.check("B armed", sf.wait_for_armed(token, "fixed_attribute", [TARGET]))
        status = _status_entity(token, "fixed_attribute")
        button = (
            status.replace("sensor.", "button.").removesuffix("_status")
            + "_test_enforce"
        )
        _light(token, TARGET, False)
        time.sleep(6)
        st = sf.get_state(token, TARGET).get("state")
        sf.check("B: rule leaves off light off", st == "off", f"target={st}")
        sf.api(token, "POST", "/api/services/button/press", {"entity_id": button})
        # The light turning on proves Force sent. Its level is not asserted:
        # this Tuya bulb powers on at its stored level and ignores the
        # brightness carried by the power-on command.
        on = sf.wait_for_state(token, TARGET, "on", timeout=15)
        sf.check(
            "B: forced press sends (target on)",
            on,
            f"target={sf.get_state(token, TARGET).get('state')} button={button}",
        )
        _delete(token, entry)

        # --- Leg C: Follow from 0 back up (Entity Guard's own off) --------
        # Source = state-only fixture sensor (no device behind it).
        _light(token, TARGET, True, brightness=100)
        sf.set_state(token, LEVEL, "100")
        time.sleep(2)
        entry = sf.create_dynamic_attribute_rule(
            token,
            f"EG Smoke OffTarget C {run}",
            LEVEL,
            [TARGET],
            target_attribute="brightness",
            value_from="state",
        )
        sf.check("C armed", sf.wait_for_armed(token, "dynamic_attribute", [TARGET]))
        sf.set_state(token, LEVEL, "0")
        sf.check(
            "C: source 0 switches target off",
            sf.wait_for_state(token, TARGET, "off", 20),
        )
        sf.set_state(token, LEVEL, "150")
        sf.check(
            "C: source back up turns target back on",
            sf.wait_for_state(token, TARGET, "on", 20),
            f"target={sf.get_state(token, TARGET).get('state')}",
        )
        time.sleep(3)
        _light(token, TARGET, False)  # a person switches it off
        time.sleep(3)
        sf.set_state(token, LEVEL, "120")
        time.sleep(6)
        st = sf.get_state(token, TARGET).get("state")
        sf.check(
            "C: person's off is respected (target stays off)",
            st == "off",
            f"target={st}",
        )
        _delete(token, entry)
    finally:
        print("Cleanup")
        for eid in list(sf.CREATED):
            try:
                sf.api(token, "DELETE", f"/api/config/config_entries/entry/{eid}")
            except Exception as e:
                print(f"  [WARN] cleanup failed for {eid}: {e}")
        for eid, st in was.items():
            try:
                on = st.get("state") == "on"
                b = st.get("attributes", {}).get("brightness")
                _light(token, eid, on, **({"brightness": b} if on and b else {}))
            except Exception as e:
                print(f"  [WARN] reset failed {eid}: {e}")
        try:
            sf.api(token, "DELETE", f"/api/states/{LEVEL}")
        except Exception as e:
            print(f"  [WARN] fixture delete failed: {e}")
        if master_was and master_was != "on":
            sf.api(
                token, "POST", "/api/services/switch/turn_off", {"entity_id": MASTER}
            )
    if sf.FAILS:
        print(f"\nSMOKE RESULT: FAILED — {sf.FAILS}")
        return 1
    print("\nSMOKE RESULT: PASSED — attribute rules leave an off light off")
    return 0


if __name__ == "__main__":
    sys.exit(main())
