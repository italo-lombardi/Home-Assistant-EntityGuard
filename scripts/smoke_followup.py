#!/usr/bin/env python3
"""Smoke test: 0.6.0 follow-up behaviours (decisions in the follow-up PR).

Targets are the allowed smoke entities or state-only fixtures painted via the
REST states API (``*.eg_smoke_*``, no device behind them). A command sent to a
fixture is a no-op in HA, but Entity Guard still counts it in
``sensor.<rule>_enforcements_total``. "Sent / not sent" is therefore read from
that counter, and skips from ``sensor.<rule>_skips_total`` plus the status
sensor's ``target_outcomes`` reason.

Legs:
  DA-7  Follow volume_level from a non-numeric source → held quietly (no send,
        no error); Test enforce → skipped(source_value_unavailable); a good
        value (0.3) is sent.
  DA-8  Follow rgb_color from a source STATE ('red') → held quietly (no send,
        no error); Test enforce → skipped(source_value_unavailable).
  DA-4  Follow brightness, target light on but reporting no brightness → held
        quietly; once the attribute appears (different value) → one send.
  DA-9  Follow rgb_color, target light goes unavailable → skipped
        (light_unavailable).
  S2    Follow state from a media_player source: idle → target ON,
        standby → target OFF.
  S9    Follow state from a source ATTRIBUTE hvac_action: heating → target ON,
        idle → target OFF.
  FA-8  Fixed temperature on an OFF water_heater → skipped(target_off), no send.
  NEW-1 Condition flips to met while the target light is off → skipped
        (light_off) fires (the condition sweep no longer drops it).
  m2    Clear history during startup grace keeps the status `starting`
        (SKIP if grace already ended when the press lands).
  NEW-2 Attribute picker: an on/off-only light offers no brightness / colour.
  S11   State picker: a cover never offers `stopped`.
  F-002 (MIS-7a) Follow a switch with a template lock + template cover
        (input_boolean-backed, eg_smoke_fixtures.yaml): source on → unlocked /
        open via lock.unlock / cover.open_cover; off → locked / closed.
  DD    (DD-livecheck) The AUTOMATION_EXAMPLES calls and templates, live:
        entity_guard.suppress / unsuppress by rule UUID (sensor.<rule>_rule_id)
        and by rule name; the "confirm manual test verified" and "loop
        detected" message templates rendered by a real automation (logbook.log)
        and read back from the logbook.

Not live-forcible (unit-locked): FA-7 (which service name was called is not
visible over REST: both land as a no-op on a fixture), DA-2 (group.* targets
are rejected by the target picker; only legacy rules carry them), S8 (needs a
latched failed outcome = a raising service on an allowed device), S12
(climate is forbidden; the water_heater capability filter is checked by unit
tests), m3 / p3 (reload note and translations, no runtime surface).

Usage: docker exec serene_booth python3 /tmp/eg_scripts/smoke_followup.py
Exit 0 = pass, 1 = fail.
"""

from __future__ import annotations

import sys
import time

sys.path.insert(0, "/workspaces/home-assistant-core/config")
import smoke_follow as sf  # shared helpers, resolved inside the container

MASTER = "switch.entity_guard_hub_master_enabled"
SWITCH = "input_boolean.ea_ctrl_kitchen_1"  # allowed real target (S2 / S9)
# State-only fixtures (no device). Painted here, deleted in finally.
BULB = "light.eg_smoke_bulb"
ONOFF = "light.eg_smoke_onoff"
PLAYER = "media_player.eg_smoke_player"
HEATER = "water_heater.eg_smoke_heater"
COVER = "cover.eg_smoke_painted_cover"  # not the template cover
TEXT = "sensor.eg_smoke_text"
LEVEL = "sensor.eg_smoke_level"
HVAC = "sensor.eg_smoke_hvac"
FLAG = "sensor.eg_smoke_flag"
FIXTURES = (BULB, ONOFF, PLAYER, HEATER, COVER, TEXT, LEVEL, HVAC, FLAG)
RGB_BULB = {"supported_color_modes": ["rgb"], "color_mode": "rgb"}
DIM_BULB = {"supported_color_modes": ["brightness"], "color_mode": "brightness"}
FLOW = "/api/config/config_entries/flow"
SETTLE = 6  # ample time for a (wrong) enforce to land


def _flow(token: str, rule: dict, answers: dict) -> dict:
    """Drive a create flow: `rule` answers the first step, `answers` maps
    step_id → payload (any other step gets {} = defaults). Returns the result
    of the last POST (create_entry, or a form the caller inspects)."""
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


def _form(token: str, rule: dict, answers: dict, stop_at: str) -> dict:
    """Walk a create flow to step `stop_at` (or the first error form), return
    that form and abort the flow (nothing is created)."""
    flow_id = sf.api(token, "POST", FLOW, {"handler": "entity_guard"})["flow_id"]
    try:
        result = sf.api(token, "POST", f"{FLOW}/{flow_id}", rule)
        while (
            result.get("type") == "form"
            and result.get("step_id") != stop_at
            and not result.get("errors")
        ):
            step = result.get("step_id", "")
            result = sf.api(token, "POST", f"{FLOW}/{flow_id}", answers.get(step, {}))
        return result
    finally:
        try:
            sf.api(token, "DELETE", f"{FLOW}/{flow_id}")
        except Exception:
            pass  # already finished / aborted


def _options(form: dict, field: str) -> list[str]:
    for f in form.get("data_schema") or []:
        if f.get("name") == field:
            opts = (f.get("selector") or {}).get("select", {}).get("options", [])
            return [o["value"] if isinstance(o, dict) else o for o in opts]
    return []


def _rule(name: str, targets: list[str], mode: str) -> dict:
    return {"rule_name": name, "target_entities": targets, "mode": mode}


def _dyn_attr(source: str, value_from: str, attribute: str) -> dict:
    return {
        "source_entity": source,
        "source_value_from": value_from,
        "attribute": attribute,
    }


def _status(token: str, mode: str, targets: list[str]) -> str:
    for s in sf.api(token, "GET", "/api/states"):
        a = s.get("attributes", {})
        if (
            s["entity_id"].endswith("_status")
            and a.get("mode") == mode
            and sorted(a.get("target_entities") or []) == sorted(targets)
        ):
            return s["entity_id"]
    raise RuntimeError(f"no status sensor for {mode} {targets}")


def _count(token: str, status: str, kind: str) -> int:
    """kind = enforcements / skips; reads sensor.<rule>_<kind>_total."""
    eid = status.removesuffix("_status") + f"_{kind}_total"
    try:
        return int(float(sf.get_state(token, eid).get("state")))
    except (TypeError, ValueError):
        return 0


def _reason(token: str, status: str, target: str) -> str | None:
    outcomes = sf.get_state(token, status).get("attributes", {}).get("target_outcomes")
    return ((outcomes or {}).get(target) or {}).get("reason")


def _wait_reason(token: str, status: str, target: str, want: str, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _reason(token, status, target) == want:
            return True
        time.sleep(1)
    return False


def _press(token: str, status: str, suffix: str) -> None:
    obj = status.removeprefix("sensor.").removesuffix("_status")
    sf.api(
        token,
        "POST",
        "/api/services/button/press",
        {"entity_id": f"button.{obj}_{suffix}"},
    )


def _delete(token: str, entry_id: str) -> None:
    sf.api(token, "DELETE", f"/api/config/config_entries/entry/{entry_id}")
    sf.CREATED.remove(entry_id)


def _held(token: str, status: str, label: str) -> None:
    """No send and no error over SETTLE seconds."""
    before = _count(token, status, "enforcements")
    time.sleep(SETTLE)
    after = _count(token, status, "enforcements")
    st = sf.get_state(token, status).get("state")
    sf.check(f"{label}: held (no send)", after == before, f"sent {after - before}")
    sf.check(f"{label}: status not error", st != "error", f"status={st}")


def _forced_unusable(token: str, status: str, target: str, label: str) -> None:
    _press(token, status, "test_enforce")
    sf.check(
        f"{label}: Test enforce → skipped(source_value_unavailable)",
        _wait_reason(token, status, target, "source_value_unavailable"),
        f"reason={_reason(token, status, target)}",
    )


def leg_da7(token: str, run: str) -> None:
    # A reported volume_level: without it the target value is None → not
    # triggered (DA-4 hold), and the good-value send below would never happen.
    sf.set_state(
        token, PLAYER, "playing", {"supported_features": 4, "volume_level": 0.5}
    )
    sf.set_state(token, TEXT, "abc")
    entry = _flow(
        token,
        _rule(f"EG Smoke FU DA7 {run}", [PLAYER], "dynamic_attribute"),
        {"dynamic_attribute_params": _dyn_attr(TEXT, "state", "volume_level")},
    )
    sf.check("DA-7 armed", sf.wait_for_armed(token, "dynamic_attribute", [PLAYER]))
    status = _status(token, "dynamic_attribute", [PLAYER])
    sf.set_state(token, TEXT, "inf")
    _held(token, status, "DA-7 non-numeric volume source")
    _forced_unusable(token, status, PLAYER, "DA-7")
    before = _count(token, status, "enforcements")
    sf.set_state(token, TEXT, "0.3")
    time.sleep(SETTLE)
    sent = _count(token, status, "enforcements") - before
    sf.check("DA-7: a good value (0.3) is sent", sent >= 1, f"sent {sent}")
    _delete(token, entry)


def leg_da8(token: str, run: str) -> None:
    sf.set_state(token, BULB, "on", {**RGB_BULB, "rgb_color": [0, 0, 255]})
    sf.set_state(token, TEXT, "red")
    entry = _flow(
        token,
        _rule(f"EG Smoke FU DA8 {run}", [BULB], "dynamic_attribute"),
        {"dynamic_attribute_params": _dyn_attr(TEXT, "state", "rgb_color")},
    )
    sf.check("DA-8 armed", sf.wait_for_armed(token, "dynamic_attribute", [BULB]))
    status = _status(token, "dynamic_attribute", [BULB])
    sf.set_state(token, TEXT, "255,0,0")
    _held(token, status, "DA-8 rgb from a source state")
    _forced_unusable(token, status, BULB, "DA-8")
    _delete(token, entry)


def leg_da4(token: str, run: str) -> None:
    sf.set_state(token, BULB, "on", DIM_BULB)  # on, but no brightness reported
    sf.set_state(token, LEVEL, "128")
    entry = _flow(
        token,
        _rule(f"EG Smoke FU DA4 {run}", [BULB], "dynamic_attribute"),
        {"dynamic_attribute_params": _dyn_attr(LEVEL, "state", "brightness")},
    )
    sf.check("DA-4 armed", sf.wait_for_armed(token, "dynamic_attribute", [BULB]))
    status = _status(token, "dynamic_attribute", [BULB])
    sf.set_state(token, LEVEL, "130")
    _held(token, status, "DA-4 target attribute missing")
    before = _count(token, status, "enforcements")
    sf.set_state(token, BULB, "on", {**DIM_BULB, "brightness": 50})
    time.sleep(SETTLE)
    sent = _count(token, status, "enforcements") - before
    sf.check("DA-4: attribute appears → one send", sent == 1, f"sent {sent}")
    _delete(token, entry)


def leg_da9(token: str, run: str) -> None:
    sf.set_state(token, BULB, "on", {**RGB_BULB, "rgb_color": [255, 0, 0]})
    sf.set_state(token, LEVEL, "on", {"rgb_color": [255, 0, 0]})
    entry = _flow(
        token,
        _rule(f"EG Smoke FU DA9 {run}", [BULB], "dynamic_attribute"),
        {
            "dynamic_attribute_params": _dyn_attr(LEVEL, "attribute", "rgb_color"),
            "source_attribute_pick": {"source_attribute": "rgb_color"},
        },
    )
    sf.check("DA-9 armed", sf.wait_for_armed(token, "dynamic_attribute", [BULB]))
    status = _status(token, "dynamic_attribute", [BULB])
    sf.set_state(token, BULB, "unavailable")
    sf.check(
        "DA-9: Follow colour on an unavailable light → skipped(light_unavailable)",
        _wait_reason(token, status, BULB, "light_unavailable"),
        f"reason={_reason(token, status, BULB)}",
    )
    _delete(token, entry)


def _follow_state(token: str, run: str, leg: str, answers: dict):
    sf.api(token, "POST", "/api/services/input_boolean/turn_off", {"entity_id": SWITCH})
    entry = _flow(
        token, _rule(f"EG Smoke FU {leg} {run}", [SWITCH], "dynamic_state"), answers
    )
    sf.check(f"{leg} armed", sf.wait_for_armed(token, "dynamic_state", [SWITCH]))
    return entry


def leg_s2(token: str, run: str) -> None:
    sf.set_state(token, PLAYER, "standby")
    entry = _follow_state(
        token,
        run,
        "S2",
        {"dynamic_state_params": {"source_entity": PLAYER, "follow_invert": False}},
    )
    sf.set_state(token, PLAYER, "idle")
    sf.check("S2: media idle → target ON", sf.wait_for_state(token, SWITCH, "on", 20))
    sf.set_state(token, PLAYER, "standby")
    sf.check(
        "S2: media standby → target OFF", sf.wait_for_state(token, SWITCH, "off", 20)
    )
    _delete(token, entry)


def leg_s9(token: str, run: str) -> None:
    sf.set_state(token, HVAC, "heat", {"hvac_action": "idle"})
    entry = _follow_state(
        token,
        run,
        "S9",
        {
            "dynamic_state_params": {
                "source_entity": HVAC,
                "follow_invert": False,
                "source_value_from": "attribute",
            },
            "source_attribute_pick": {"source_attribute": "hvac_action"},
        },
    )
    sf.set_state(token, HVAC, "heat", {"hvac_action": "heating"})
    sf.check(
        "S9: hvac_action heating → target ON",
        sf.wait_for_state(token, SWITCH, "on", 20),
    )
    sf.set_state(token, HVAC, "heat", {"hvac_action": "idle"})
    sf.check(
        "S9: hvac_action idle → target OFF",
        sf.wait_for_state(token, SWITCH, "off", 20),
    )
    _delete(token, entry)


def leg_fa8(token: str, run: str) -> None:
    sf.set_state(token, HEATER, "eco", {"supported_features": 1, "temperature": 40})
    entry = _flow(
        token,
        _rule(f"EG Smoke FU FA8 {run}", [HEATER], "fixed_attribute"),
        {
            "attribute": {"attribute": "temperature"},
            "attribute_params": {
                "operator": "gt",
                "threshold": 0,
                "target_value": 50,
                "delay_seconds": 0,
            },
        },
    )
    sf.check("FA-8 armed", sf.wait_for_armed(token, "fixed_attribute", [HEATER]))
    status = _status(token, "fixed_attribute", [HEATER])
    before = _count(token, status, "enforcements")
    sf.set_state(token, HEATER, "off", {"supported_features": 1, "temperature": 40})
    sf.check(
        "FA-8: OFF water_heater → skipped(target_off)",
        _wait_reason(token, status, HEATER, "target_off"),
        f"reason={_reason(token, status, HEATER)}",
    )
    sent = _count(token, status, "enforcements") - before
    sf.check("FA-8: nothing sent to the off heater", sent == 0, f"sent {sent}")
    _delete(token, entry)


def leg_new1(token: str, run: str) -> None:
    sf.set_state(token, BULB, "off", DIM_BULB)
    sf.set_state(token, FLAG, "off")
    entry = _flow(
        token,
        _rule(f"EG Smoke FU NEW1 {run}", [BULB], "fixed_attribute"),
        {
            "attribute": {"attribute": "brightness"},
            "attribute_params": {
                "operator": "gt",
                "threshold": 0,
                "target_value": 100,
                "delay_seconds": 0,
            },
            "extras": {"add_flags": True},
            "flags": {"entity": FLAG, "match_state": "on", "add_another": False},
        },
    )
    sf.check("NEW-1 armed", sf.wait_for_armed(token, "fixed_attribute", [BULB]))
    status = _status(token, "fixed_attribute", [BULB])
    skips = _count(token, status, "skips")
    sf.set_state(token, FLAG, "on")
    sf.check(
        "NEW-1: condition met while light off → skipped(light_off)",
        _wait_reason(token, status, BULB, "light_off"),
        f"reason={_reason(token, status, BULB)}",
    )
    got = _count(token, status, "skips") - skips
    sf.check("NEW-1: skip counted once", got == 1, f"skips +{got}")
    _delete(token, entry)


def leg_m2(token: str, run: str) -> None:
    sf.set_state(token, BULB, "on", DIM_BULB)
    entry = _flow(
        token,
        _rule(f"EG Smoke FU M2 {run}", [BULB], "fixed_attribute"),
        {
            "attribute": {"attribute": "brightness"},
            "attribute_params": {
                "operator": "gt",
                "threshold": 0,
                "target_value": 100,
                "delay_seconds": 0,
            },
        },
    )
    created = time.time()
    status = None
    while status is None and time.time() < created + 15:
        try:
            status = _status(token, "fixed_attribute", [BULB])
        except RuntimeError:
            time.sleep(0.5)
    name = "m2: Clear history in grace keeps `starting`"
    if status is None or sf.get_state(token, status).get("state") != "starting":
        sf.skip(name, "grace already over before the press")
    else:
        _press(token, status, "clear_history_counters")
        time.sleep(1)
        st = sf.get_state(token, status).get("state")
        # Grace is >= 5 s (EG_STARTUP_GRACE_SECONDS floor used by the smokes):
        # a non-`starting` read inside 4 s of creation is the bug, later it
        # may just be grace ending.
        if st == "starting" or time.time() - created < 4:
            sf.check(name, st == "starting", f"status={st}")
        else:
            sf.skip(name, f"status={st}, grace may have ended during the press")
    _delete(token, entry)


def leg_new2(token: str, run: str) -> None:
    sf.set_state(token, ONOFF, "on", {"supported_color_modes": ["onoff"]})
    form = _form(
        token,
        _rule(f"EG Smoke FU NEW2 {run}", [ONOFF], "fixed_attribute"),
        {},
        stop_at="attribute",
    )
    errors = form.get("errors") or {}
    opts = _options(form, "attribute")
    bad = {"brightness", "rgb_color", "color_temp_kelvin"} & set(opts)
    sf.check(
        "NEW-2: on/off-only light offers no brightness / colour attribute",
        bool(errors) or (form.get("step_id") == "attribute" and not bad),
        f"step={form.get('step_id')} options={opts} errors={errors}",
    )


def leg_s11(token: str, run: str) -> None:
    sf.set_state(token, COVER, "open", {"supported_features": 15})
    form = _form(
        token,
        _rule(f"EG Smoke FU S11 {run}", [COVER], "fixed_state"),
        {},
        stop_at="state",
    )
    opts = _options(form, "target_state")
    sf.check(
        "S11: cover state picker offers no `stopped`",
        form.get("step_id") == "state" and opts and "stopped" not in opts,
        f"step={form.get('step_id')} options={opts}",
    )


LOCK = "lock.eg_smoke_lock"  # template fixtures (eg_smoke_fixtures.yaml)
TCOVER = "cover.eg_smoke_cover"
BOLT = "input_boolean.eg_smoke_lock_bolt"
COVER_OPEN = "input_boolean.eg_smoke_cover_open"


def _boolean(token: str, eid: str, on: bool) -> None:
    sf.api(
        token,
        "POST",
        f"/api/services/input_boolean/turn_{'on' if on else 'off'}",
        {"entity_id": eid},
    )


def _template_fixtures(token: str) -> bool:
    if all(sf.get_state(token, e) for e in (LOCK, TCOVER)):
        return True
    # Deployed yaml not loaded yet: both reloads are restart-free.
    sf.api(token, "POST", "/api/services/input_boolean/reload", {})
    sf.api(token, "POST", "/api/services/template/reload", {})
    time.sleep(3)
    return all(sf.get_state(token, e) for e in (LOCK, TCOVER))


def leg_f002(token: str, run: str) -> None:
    if not _template_fixtures(token):
        sf.skip("F-002 follow lock/cover", "template lock/cover fixtures not deployed")
        return
    sf.api(token, "POST", "/api/services/input_boolean/turn_off", {"entity_id": SWITCH})
    _boolean(token, BOLT, True)  # locked
    _boolean(token, COVER_OPEN, False)  # closed
    try:
        entry = _flow(
            token,
            _rule(f"EG Smoke FU F002 {run}", [LOCK, TCOVER], "dynamic_state"),
            {
                "dynamic_state_params": {
                    "source_entity": SWITCH,
                    "follow_invert": False,
                },
                "safety": {"safety_acknowledged": True},
            },
        )
        sf.check(
            "F-002 armed", sf.wait_for_armed(token, "dynamic_state", [LOCK, TCOVER])
        )
        sf.api(
            token, "POST", "/api/services/input_boolean/turn_on", {"entity_id": SWITCH}
        )
        sf.check(
            "F-002: source on → lock unlocked",
            sf.wait_for_state(token, LOCK, "unlocked", 20),
        )
        sf.check(
            "F-002: source on → cover open",
            sf.wait_for_state(token, TCOVER, "open", 20),
        )
        sf.api(
            token, "POST", "/api/services/input_boolean/turn_off", {"entity_id": SWITCH}
        )
        sf.check(
            "F-002: source off → lock locked",
            sf.wait_for_state(token, LOCK, "locked", 20),
        )
        sf.check(
            "F-002: source off → cover closed",
            sf.wait_for_state(token, TCOVER, "closed", 20),
        )
        _delete(token, entry)
    finally:
        _boolean(token, BOLT, True)
        _boolean(token, COVER_OPEN, False)


DD_AID = "eg_smoke_fu_dd_template"
# Verbatim message templates from AUTOMATION_EXAMPLES.md.
DD_VERIFIED_MSG = (
    "Manual test of {{ trigger.event.data.rule_name }} verified\n"
    "{{ trigger.event.data.target_entity_id }}."
)
DD_LOOP_MSG = (
    'Rule "{{ trigger.event.data.rule_name }}" tripped loop protection\n'
    "({{ trigger.event.data.cause }}) on {{ trigger.event.data.entity_id }}.\n"
    "Rule auto-suppressed until {{ as_timestamp(trigger.event.data.suppressed_until)"
    " | timestamp_custom('%H:%M') }}."
)


def _dd_automation(token: str, trigger: dict, message: str, tag: str) -> None:
    cfg = {
        "id": DD_AID,
        "alias": DD_AID,
        "trigger": [trigger],
        "action": [
            {
                "service": "logbook.log",
                "data": {"name": tag, "message": message},
            }
        ],
    }
    r = sf.api(token, "POST", f"/api/config/automation/config/{DD_AID}", cfg)
    if r.get("result") != "ok":
        raise RuntimeError(f"DD automation create failed: {r}")
    sf.api(token, "POST", "/api/services/automation/reload", {})
    time.sleep(3)


def _logbook_message(token: str, since: str, tag: str, timeout=20) -> str | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for e in sf.api(token, "GET", f"/api/logbook/{since}") or []:
            if e.get("name") == tag:
                return " ".join(str(e.get("message", "")).split())
        time.sleep(1)
    return None


def _wait_status(token: str, status: str, want: bool, timeout=10) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if (sf.get_state(token, status).get("state") == "suppressed") == want:
            return True
        time.sleep(0.5)
    return False


def _rule_uuid(token: str, name: str) -> str:
    """The rule's UUID (= sensor.<rule>_rule_id state) from list_rules."""
    resp = sf.api(
        token, "POST", "/api/services/entity_guard/list_rules?return_response", {}
    )
    for rule in resp["service_response"]["rules"]:
        if rule["name"] == name:
            return rule["rule_id"]
    raise RuntimeError(f"list_rules has no rule named {name!r}")


def leg_dd(token: str, run: str) -> None:
    import re
    from datetime import datetime, timezone

    name = f"EG Smoke FU DD {run}"
    since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sf.api(token, "POST", "/api/services/input_boolean/turn_on", {"entity_id": SWITCH})
    entry = _flow(
        token,
        _rule(name, [SWITCH], "fixed_state"),
        {
            "state": {
                "trigger_states": ["off"],
                "target_state": "on",
                "delay_seconds": 0,
            },
            "extras": {"verify_enabled": True},
        },
    )
    try:
        sf.check("DD armed", sf.wait_for_armed(token, "fixed_state", [SWITCH]))
        obj = name.lower().replace(" ", "_")
        status = f"sensor.{obj}_status"
        # sensor.<rule>_rule_id is disabled by default (README), so it has no
        # state here; read the same UUID from list_rules instead.
        uuid = _rule_uuid(token, name)
        for label, rid in (("rule UUID", uuid), ("rule name", name)):
            sf.api(
                token,
                "POST",
                "/api/services/entity_guard/suppress",
                {"rule_id": rid, "duration_minutes": 60},
            )
            sf.check(f"DD: suppress by {label}", _wait_status(token, status, True))
            sf.api(
                token,
                "POST",
                "/api/services/entity_guard/unsuppress",
                {"rule_id": rid},
            )
            sf.check(f"DD: unsuppress by {label}", _wait_status(token, status, False))

        tag = f"eg_smoke_dd_verified_{run}"
        _dd_automation(
            token,
            {
                "platform": "event",
                "event_type": "entity_guard_enforced_verified",
                "event_data": {"forced": True},
            },
            DD_VERIFIED_MSG,
            tag,
        )
        _press(token, status, "test_enforce")
        msg = _logbook_message(token, since, tag)
        sf.check(
            "DD: verified template renders rule name + target",
            msg == f"Manual test of {name} verified {SWITCH}.",
            f"message={msg!r}",
        )
    finally:
        _delete(token, entry)  # before the loop rule: same target

    tag = f"eg_smoke_dd_loop_{run}"
    _dd_automation(
        token,
        {"platform": "event", "event_type": "entity_guard_loop_detected"},
        DD_LOOP_MSG,
        tag,
    )
    loop_name = f"EG Smoke FU DD Loop {run}"
    entry = _flow(
        token,
        _rule(loop_name, [SWITCH], "fixed_state"),
        {
            "state": {
                "trigger_states": ["off"],
                "target_state": "on",
                "delay_seconds": 0,
            },
            "extras": {"custom_rate_limit": True},
            "advanced": {"rate_limit_enabled": True, "max_enforcements_per_minute": 2},
        },
    )
    sf.check("DD loop armed", sf.wait_for_armed(token, "fixed_state", [SWITCH]))
    msg = None
    for _ in range(6):  # 3rd EG re-enforce inside a minute trips the limit
        sf.api(
            token, "POST", "/api/services/input_boolean/turn_off", {"entity_id": SWITCH}
        )
        sf.wait_for_state(token, SWITCH, "on", 5)
        msg = _logbook_message(token, since, tag, timeout=2)
        if msg:
            break
    want = re.compile(
        rf'^Rule "{re.escape(loop_name)}" tripped loop protection \(rate_limit\) on '
        rf"{re.escape(SWITCH)}\. Rule auto-suppressed until \d{{2}}:\d{{2}}\.$"
    )
    sf.check(
        "DD: loop_detected template renders name, cause, target, HH:MM",
        bool(msg and want.match(msg)),
        f"message={msg!r}",
    )
    _delete(token, entry)


LEGS = (
    leg_da7,
    leg_da8,
    leg_da4,
    leg_da9,
    leg_s2,
    leg_s9,
    leg_fa8,
    leg_new1,
    leg_m2,
    leg_new2,
    leg_s11,
    leg_f002,
    leg_dd,
)


def main() -> int:
    token = sf.mint_token()
    master_was = sf.get_state(token, MASTER).get("state")
    if master_was != "on":
        sf.api(token, "POST", "/api/services/switch/turn_on", {"entity_id": MASTER})
        time.sleep(2)
    switch_was = sf.get_state(token, SWITCH).get("state")
    run = str(int(time.time()))
    try:
        for leg in LEGS:
            print(f"--- {leg.__name__}")
            try:
                leg(token, run)
            except Exception as e:  # one broken leg must not hide the others
                sf.check(f"{leg.__name__} ran", False, repr(e))
    finally:
        print("Cleanup")
        try:
            sf.api(token, "DELETE", f"/api/config/automation/config/{DD_AID}")
            sf.api(token, "POST", "/api/services/automation/reload", {})
        except Exception:
            pass  # DD leg never installed it
        for eid in list(sf.CREATED):
            try:
                sf.api(token, "DELETE", f"/api/config/config_entries/entry/{eid}")
            except Exception as e:
                print(f"  [WARN] cleanup failed for {eid}: {e}")
        for eid in FIXTURES:
            try:
                sf.api(token, "DELETE", f"/api/states/{eid}")
            except Exception:
                pass  # never painted by this run
        if switch_was in ("on", "off"):
            sf.api(
                token,
                "POST",
                f"/api/services/input_boolean/turn_{switch_was}",
                {"entity_id": SWITCH},
            )
        if master_was and master_was != "on":
            sf.api(
                token, "POST", "/api/services/switch/turn_off", {"entity_id": MASTER}
            )
    if sf.FAILS:
        print(f"\nSMOKE RESULT: FAILED — {sf.FAILS}")
        return 1
    print("\nSMOKE RESULT: PASSED — 0.6.0 follow-up behaviours")
    return 0


if __name__ == "__main__":
    sys.exit(main())
