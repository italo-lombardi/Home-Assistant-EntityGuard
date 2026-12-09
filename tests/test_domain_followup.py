"""0.6.0 follow-up, domains pack.

S2 (decision 1): a media_player in a Follow rule reads on/playing/paused/idle/
buffering as ON and off/standby as OFF — as target and as source.
FA-7 (decision 2): an attribute rule writes each target with its own domain's
service. A water_heater in a temperature rule gets water_heater.set_temperature;
any other target outside the attribute service's domain (fan in a brightness
rule, legacy group.*) is skipped no_service_mapping: no call, no "enforced".
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from custom_components.entity_guard.const import (
    DOMAIN,
    EVENT_ENFORCED,
    EVENT_SKIPPED,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_FIXED_ATTRIBUTE,
)
from custom_components.entity_guard.issue_helpers import unsupported_domain_issue_id

from .test_rule_engine_follow import _make_config, _make_engine

MP_ON = ["on", "playing", "paused", "idle", "buffering"]
MP_OFF = ["off", "standby"]


@pytest.fixture
async def engines():
    """Engines to unload at teardown, also when an assert failed. These engines
    are never set up (async_evaluate is driven directly, no listeners), so grace
    is ended by the flag rather than by the grace timer."""
    made: list = []
    yield made
    for engine in made:
        await engine.async_unload()


def _follow(hass, engines, **overrides):
    engine = _make_engine(hass, _make_config(**overrides))
    engines.append(engine)
    engine._startup_complete = True
    calls = []
    for svc in ("turn_on", "turn_off"):
        hass.services.async_register(
            "media_player", svc, callback(lambda c: calls.append(c))
        )
        hass.services.async_register("switch", svc, callback(lambda c: calls.append(c)))
    return engine, calls


@pytest.mark.parametrize("state", MP_ON)
async def test_media_player_target_on_states_are_compliant(
    hass: HomeAssistant, engines, state
):
    """Source on, target media_player in an ON state: compliant, no turn_on."""
    engine, calls = _follow(hass, engines, target_entities=["media_player.tv"])
    hass.states.async_set("binary_sensor.motion", "on")
    hass.states.async_set("media_player.tv", state)

    await engine.async_evaluate("media_player.tv", hass.states.get("media_player.tv"))
    await hass.async_block_till_done()
    assert calls == []
    assert engine.target_compliance() == {"media_player.tv": True}


@pytest.mark.parametrize("state", MP_ON)
async def test_media_player_target_on_states_turned_off(
    hass: HomeAssistant, engines, state
):
    """Source off, target media_player in an ON state: turned off."""
    engine, calls = _follow(hass, engines, target_entities=["media_player.tv"])
    hass.states.async_set("binary_sensor.motion", "off")
    hass.states.async_set("media_player.tv", state)

    await engine.async_evaluate("media_player.tv", hass.states.get("media_player.tv"))
    await hass.async_block_till_done()
    assert [(c.domain, c.service) for c in calls] == [("media_player", "turn_off")]


@pytest.mark.parametrize("state", MP_OFF)
async def test_media_player_target_off_states_turned_on(
    hass: HomeAssistant, engines, state
):
    engine, calls = _follow(hass, engines, target_entities=["media_player.tv"])
    hass.states.async_set("binary_sensor.motion", "on")
    hass.states.async_set("media_player.tv", state)

    await engine.async_evaluate("media_player.tv", hass.states.get("media_player.tv"))
    await hass.async_block_till_done()
    assert [(c.domain, c.service) for c in calls] == [("media_player", "turn_on")]


@pytest.mark.parametrize(
    ("state", "want"),
    [(s, "turn_on") for s in MP_ON] + [(s, "turn_off") for s in MP_OFF],
)
async def test_media_player_source_states(hass: HomeAssistant, engines, state, want):
    """A media_player SOURCE drives the target with the same on/off split."""
    engine, calls = _follow(
        hass, engines, source_entity="media_player.tv", target_entities=["switch.amp"]
    )
    hass.states.async_set("media_player.tv", state)
    hass.states.async_set("switch.amp", "off" if want == "turn_on" else "on")

    await engine.async_evaluate("switch.amp", hass.states.get("switch.amp"))
    await hass.async_block_till_done()
    assert [(c.domain, c.service) for c in calls] == [("switch", want)]


def _attr_engine(hass, engines, mode, target, attr, src_value, fixed):
    op, thr = fixed
    config = _make_config(
        mode=mode,
        target_entities=[target],
        attribute=attr,
        operator=op if mode == MODE_FIXED_ATTRIBUTE else None,
        threshold=thr if mode == MODE_FIXED_ATTRIBUTE else None,
        target_value=thr if mode == MODE_FIXED_ATTRIBUTE else None,
        source_entity="input_number.src",
    )
    engine = _make_engine(hass, config)
    engines.append(engine)
    engine._startup_complete = True
    skipped, enforced = [], []
    hass.bus.async_listen(EVENT_SKIPPED, callback(lambda e: skipped.append(e)))
    hass.bus.async_listen(EVENT_ENFORCED, callback(lambda e: enforced.append(e)))
    hass.states.async_set("input_number.src", src_value)
    return engine, skipped, enforced


@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_water_heater_temperature_uses_its_own_service(
    hass: HomeAssistant, engines, mode
):
    wh, climate = AsyncMock(), AsyncMock()
    hass.services.async_register("water_heater", "set_temperature", wh)
    hass.services.async_register("climate", "set_temperature", climate)
    engine, skipped, enforced = _attr_engine(
        hass, engines, mode, "water_heater.tank", "temperature", "50", ("gt", 55)
    )
    hass.states.async_set("water_heater.tank", "eco", {"temperature": 60})

    await engine.async_evaluate(
        "water_heater.tank", hass.states.get("water_heater.tank")
    )
    await hass.async_block_till_done()
    climate.assert_not_awaited()
    wh.assert_awaited_once()
    assert wh.await_args.args[0].data["entity_id"] == "water_heater.tank"
    assert skipped == []
    assert len(enforced) == 1


# (target, attribute, the attribute service that must NOT be called)
FOREIGN = [
    ("fan.ceiling", "brightness", ("light", "turn_on")),
    ("climate.room", "volume_level", ("media_player", "volume_set")),
    ("light.lamp", "temperature", ("climate", "set_temperature")),
    # Legacy group.* (pre-#52 rule): never light.turn_on, which HA would expand
    # to every member and power them on.
    ("group.living", "brightness", ("light", "turn_on")),
]


@pytest.mark.parametrize(("target", "attr", "svc"), FOREIGN)
async def test_foreign_domain_target_is_skipped(
    hass: HomeAssistant, engines, target, attr, svc
):
    """Fixed, follow and forced: no call, skipped no_service_mapping, no enforced."""
    service = AsyncMock()
    hass.services.async_register(*svc, service)
    for mode in (MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE):
        engine, skipped, enforced = _attr_engine(
            hass, engines, mode, target, attr, "0.5", ("gt", 0.1)
        )
        hass.states.async_set(target, "on", {attr: 0.9})

        await engine.async_evaluate(target, hass.states.get(target))
        await engine.async_test_enforce()
        await hass.async_block_till_done()
        service.assert_not_awaited()
        assert [e.data["reason"] for e in skipped] == ["no_service_mapping"] * 2
        assert enforced == []


@pytest.mark.parametrize(("target", "attr", "svc"), FOREIGN)
@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_foreign_domain_repair_only_for_unmapped_domain(
    hass: HomeAssistant, engines, target, attr, svc, mode
):
    """A legacy attribute rule on a domain Entity Guard DOES drive (brightness on a
    fan, volume_level on a climate) only skips: no "can't control the fan domain"
    repair card. group.* (in neither service map) still raises it."""
    hass.services.async_register(*svc, AsyncMock())
    engine, skipped, _ = _attr_engine(
        hass, engines, mode, target, attr, "0.5", ("gt", 0.1)
    )
    hass.states.async_set(target, "on", {attr: 0.9})

    await engine.async_evaluate(target, hass.states.get(target))
    await engine.async_test_enforce()
    await hass.async_block_till_done()

    assert [e.data["reason"] for e in skipped] == ["no_service_mapping"] * 2
    registry = ir.async_get(hass)
    issue_id = unsupported_domain_issue_id(target.split(".")[0])
    if target.startswith("group."):
        assert engine.raised_issue_ids == {issue_id}
        assert registry.async_get_issue(DOMAIN, issue_id) is not None
    else:
        assert engine.raised_issue_ids == set()
        assert registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(("target", "attr", "svc"), FOREIGN)
@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_foreign_domain_target_compliance_is_null(
    hass: HomeAssistant, engines, target, attr, svc, mode
):
    """The rule can never drive this target, so it is not judged: null, not a
    ⚠ that no enforce can ever clear."""
    engine, _, _ = _attr_engine(hass, engines, mode, target, attr, "0.5", ("gt", 0.1))
    hass.states.async_set(target, "on", {attr: 0.9})

    assert engine.target_compliance() == {target: None}


# A non-numeric target attribute ("abc") and a huge int (HA stores any attribute
# value; float(10**400) raises OverflowError, not ValueError) must behave the same.
UNPARSABLE = ["abc", 10**400]


@pytest.mark.parametrize("bad", UNPARSABLE)
async def test_fixed_numeric_trigger_holds_on_unparsable_target_value(
    hass: HomeAssistant, engines, bad
):
    """fixed_attribute numeric trigger: unparsable target value → hold (no call,
    no skip), never an exception out of async_evaluate."""
    light = AsyncMock()
    hass.services.async_register("light", "turn_on", light)
    engine, skipped, enforced = _attr_engine(
        hass,
        engines,
        MODE_FIXED_ATTRIBUTE,
        "light.lamp",
        "brightness",
        "0.5",
        ("gt", 0.1),
    )
    hass.states.async_set("light.lamp", "on", {"brightness": bad})

    await engine.async_evaluate("light.lamp", hass.states.get("light.lamp"))
    await hass.async_block_till_done()

    light.assert_not_awaited()
    assert skipped == []
    assert enforced == []


@pytest.mark.parametrize("bad", UNPARSABLE)
async def test_follow_attribute_enforces_on_unparsable_target_value(
    hass: HomeAssistant, engines, bad
):
    """dynamic_attribute: an unparsable target value never equals the source
    value (string compare), so the rule enforces — no exception."""
    light = AsyncMock()
    hass.services.async_register("light", "turn_on", light)
    engine, skipped, enforced = _attr_engine(
        hass,
        engines,
        MODE_DYNAMIC_ATTRIBUTE,
        "light.lamp",
        "brightness",
        "50",
        ("gt", 0.1),
    )
    hass.states.async_set("light.lamp", "on", {"brightness": bad})

    await engine.async_evaluate("light.lamp", hass.states.get("light.lamp"))
    await hass.async_block_till_done()

    light.assert_awaited_once()
    assert skipped == []
    assert len(enforced) == 1


async def test_attr_values_match_huge_int_falls_back_to_string_compare(
    hass: HomeAssistant, engines
):
    engine, _, _ = _attr_engine(
        hass,
        engines,
        MODE_DYNAMIC_ATTRIBUTE,
        "light.lamp",
        "brightness",
        "50",
        ("gt", 0.1),
    )
    assert engine._attr_values_match("brightness", 10**400, 10**400) is True
    assert engine._attr_values_match("brightness", 50, 10**400) is False
    assert engine._attr_values_match("brightness", 10**400, 50) is False


@pytest.mark.parametrize("bad", UNPARSABLE)
@pytest.mark.parametrize("mode", [MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE])
async def test_target_compliance_null_on_unparsable_target_value(
    hass: HomeAssistant, engines, bad, mode
):
    engine, _, _ = _attr_engine(
        hass, engines, mode, "light.lamp", "brightness", "50", ("gt", 0.1)
    )
    hass.states.async_set("light.lamp", "on", {"brightness": bad})

    assert engine.target_compliance() == {"light.lamp": None}
