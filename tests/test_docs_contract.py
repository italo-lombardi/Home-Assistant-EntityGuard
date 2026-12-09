"""Docs contract: YAML examples in the user docs must match the real code.

Every fenced ```yaml (or unlabelled) block in the user docs that mentions
``entity_guard`` is parsed with PyYAML (node graph, so each hit keeps its
line number) and checked:

* ``event_type: entity_guard_*``   -> must be a real ``const.EVENT_*`` value.
* ``trigger: entity_guard.<key>``  -> must be a real integration trigger key.
* ``service:`` / ``action: entity_guard.<name>`` -> service must be registered
  and its ``data:`` block must pass the REAL voluptuous schema.

Prose (whole file, not just YAML): every service reference must name a real
service. A reference is ``entity_guard.<name>`` (not part of a longer dotted
path such as ``sensor.x`` or a URL fragment, and not on a ``trigger:`` /
``platform:`` line, which the trigger check covers), or a backticked
`` `<name>` service`` with or without the ``entity_guard.`` prefix.

Templates: any string value containing ``{{`` (a Jinja template, rendered by
HA at runtime) is replaced with the placeholder ``"1"`` before validation.
``"1"`` passes both ``cv.string`` and the coerced ``cv.positive_int`` fields,
so templated values are type-plausible; only the field NAMES and literal
values are really checked.

Payload fields: every ``trigger.event.data.<f>`` / ``trigger.event_data.<f>``
(also ``['f']`` / ``.get('f')``) inside an automation (a mapping with a
``trigger:`` / ``triggers:`` list) is checked against the payload keys of the
events that automation's triggers resolve to (``event_type: entity_guard_*``
or ``trigger: entity_guard.<key>``). The field must exist on EVERY resolved
event. Payload keys come from an AST walk of every
``hass.bus.async_fire(EVENT_X, ...)`` in rule_engine.py / services.py (dict
literal, or a local dict built by assignment + ``d["k"] = ...``). A key whose
value comes from ``_get_rule_entity_id()`` is the rule's status sensor, not
the target. Rendering it is flagged when it is the status sensor on every
resolved event (use ``target_entity_id``). A field reference whose event
cannot be resolved fails, unless the automation's event triggers are all
non-Entity-Guard events. A reference with a fallback (``| default(...)`` or
``.get('f', fallback)``) is optional: it must exist on at least one resolved
event, and is only checked against the events that carry it.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
import voluptuous as vol
import yaml

from custom_components.entity_guard import const, services
from custom_components.entity_guard.device_trigger import TRIGGER_TYPE_EVENT

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "custom_components" / const.DOMAIN
DOCS = ("README.md", "AUTOMATION_EXAMPLES.md", "BEHAVIOR_REFERENCE.md", "info.md")
FENCE = re.compile(r"^[ \t]*```([\w-]*)[ \t]*\n(.*?)^[ \t]*```", re.M | re.S)
PREFIX = f"{const.DOMAIN}."
TEMPLATE_PLACEHOLDER = "1"

EVENT_TYPES = {
    v for k, v in vars(const).items() if k.startswith("EVENT_") and isinstance(v, str)
}
SCHEMAS: dict[str, vol.Schema] = {
    const.SERVICE_SUPPRESS: services.SUPPRESS_SCHEMA,
    const.SERVICE_UNSUPPRESS: services.UNSUPPRESS_SCHEMA,
    const.SERVICE_CLEAR_HISTORY: services.CLEAR_HISTORY_SCHEMA,
    const.SERVICE_LIST_RULES: services.LIST_RULES_SCHEMA,
    const.SERVICE_PANIC_STOP: services.PANIC_STOP_SCHEMA,
}


def _blocks() -> list[tuple[str, int, str]]:
    """(doc, first body line, body) for every YAML block mentioning the domain."""
    out = []
    for doc in DOCS:
        text = (ROOT / doc).read_text(encoding="utf-8")
        for m in FENCE.finditer(text):
            if m.group(1) in ("", "yaml", "yml") and const.DOMAIN in m.group(2):
                out.append((doc, text.count("\n", 0, m.start(2)) + 1, m.group(2)))
    return out


def _detemplate(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _detemplate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_detemplate(v) for v in value]
    if isinstance(value, str) and "{{" in value:
        return TEMPLATE_PLACEHOLDER
    return value


def _walk(node: yaml.Node, loc: str, base: int, found: dict[str, list]) -> None:
    if isinstance(node, yaml.SequenceNode):
        for child in node.value:
            _walk(child, loc, base, found)
        return
    if not isinstance(node, yaml.MappingNode):
        return
    pairs = {k.value: v for k, v in node.value if isinstance(k, yaml.ScalarNode)}
    for key, val in pairs.items():
        if not isinstance(val, yaml.ScalarNode) or not isinstance(val.value, str):
            continue
        where = f"{loc}:{base + val.start_mark.line}"
        text = f"{key}: {val.value}"
        if key == "event_type" and val.value.startswith(f"{const.DOMAIN}_"):
            found["event"].append(pytest.param(val.value, text, id=where))
        elif key in ("trigger", "platform") and val.value.startswith(PREFIX):
            found["trigger"].append(pytest.param(val.value, text, id=where))
        elif key in ("service", "action") and val.value.startswith(PREFIX):
            data_node = pairs.get("data")
            data = yaml.safe_load(yaml.serialize(data_node)) if data_node else {}
            found["service"].append(pytest.param(val.value, data, text, id=where))
    for _, child in node.value:
        _walk(child, loc, base, found)


def _collect() -> tuple[dict[str, list], list[str]]:
    found: dict[str, list] = {"event": [], "trigger": [], "service": []}
    unparseable = []
    for doc, line, body in _blocks():
        try:
            nodes = list(yaml.compose_all(body))
        except yaml.YAMLError as err:
            unparseable.append(f"{doc}:{line}: {err}")
            continue
        for node in nodes:
            _walk(node, doc, line, found)
    return found, unparseable


FOUND, UNPARSEABLE = _collect()

PROSE_REFS = (
    re.compile(rf"(?<![\w.]){re.escape(PREFIX)}([a-z_]+)"),
    re.compile(rf"`(?:{re.escape(PREFIX)})?([a-z_]+)` services?\b"),
)
TRIGGER_LINE = re.compile(rf"^\s*-?\s*(?:trigger|platform):\s*{re.escape(PREFIX)}")


def _prose_refs() -> list:
    out = []
    for doc in DOCS:
        lines = (ROOT / doc).read_text(encoding="utf-8").splitlines()
        for n, line in enumerate(lines, 1):
            if TRIGGER_LINE.match(line):
                continue
            names = dict.fromkeys(
                m.group(1) for rx in PROSE_REFS for m in rx.finditer(line)
            )
            out += [pytest.param(name, line.strip(), id=f"{doc}:{n}") for name in names]
    return out


def test_extraction_found_occurrences() -> None:
    """Guard against the parser silently matching nothing."""
    assert all(FOUND.values()), {k: len(v) for k, v in FOUND.items()}


def test_schema_map_matches_services_yaml() -> None:
    declared = yaml.safe_load((PKG / "services.yaml").read_text())
    assert set(SCHEMAS) == set(declared)


def test_doc_yaml_parses() -> None:
    assert not UNPARSEABLE, (
        f"YAML blocks mentioning {const.DOMAIN} do not parse: {UNPARSEABLE}"
    )


@pytest.mark.parametrize(("event_type", "text"), FOUND["event"])
def test_doc_event_type_exists(event_type: str, text: str) -> None:
    assert event_type in EVENT_TYPES, (
        f"`{text}` is not a real Entity Guard event; valid: {sorted(EVENT_TYPES)}"
    )


@pytest.mark.parametrize(("trigger", "text"), FOUND["trigger"])
def test_doc_trigger_exists(trigger: str, text: str) -> None:
    key = trigger.removeprefix(PREFIX)
    assert key in TRIGGER_TYPE_EVENT, (
        f"`{text}` is not a real Entity Guard trigger; valid: {sorted(TRIGGER_TYPE_EVENT)}"
    )


@pytest.mark.parametrize(("service", "data", "text"), FOUND["service"])
def test_doc_service_call_valid(service: str, data: Any, text: str) -> None:
    name = service.removeprefix(PREFIX)
    assert name in SCHEMAS, f"`{text}`: no such service; valid: {sorted(SCHEMAS)}"
    try:
        SCHEMAS[name](_detemplate(data))
    except vol.Invalid as err:
        pytest.fail(f"`{text}` data {data!r} rejected by real schema: {err}")


@pytest.mark.parametrize(("name", "text"), _prose_refs())
def test_doc_prose_service_ref_exists(name: str, text: str) -> None:
    assert name in SCHEMAS, (
        f"`{PREFIX}{name}` is not a real service; valid: {sorted(SCHEMAS)}\n  {text}"
    )


# ---------------------------------------------------------------- payload fields

RULE_SENSOR_CALL = "_get_rule_entity_id"
FIELD_REF = re.compile(
    r"trigger\.event(?:\.data|_data)"
    r"(?:\.get\(\s*['\"](\w+)['\"]|\[\s*['\"](\w+)['\"]\s*\]|\.(\w+))"
)


def _is_optional(m: re.Match) -> bool:
    """True when the field reference carries a fallback."""
    rest = m.string[m.end() :]
    if m.group(1):
        return rest.lstrip().startswith(",")
    return re.match(r"\s*\|\s*default\(", rest) is not None


def _is_rule_sensor(value: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Attribute) and n.attr == RULE_SENSOR_CALL
        for n in ast.walk(value)
    )


def _payloads() -> tuple[dict[str, dict[str, bool]], list[str]]:
    """event_type -> {payload key: value is the rule status sensor}; + unresolved fires."""
    out: dict[str, dict[str, bool]] = {}
    unresolved: list[str] = []
    for mod in ("rule_engine.py", "services.py"):
        tree = ast.parse((PKG / mod).read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            local: dict[str, list[tuple[ast.AST, ast.AST]]] = {}
            for n in ast.walk(fn):
                if isinstance(n, (ast.Assign, ast.AnnAssign)):
                    targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                    for t in targets:
                        if isinstance(t, ast.Name) and isinstance(n.value, ast.Dict):
                            local.setdefault(t.id, []).extend(
                                zip(n.value.keys, n.value.values, strict=True)
                            )
                        elif isinstance(t, ast.Subscript) and isinstance(
                            t.value, ast.Name
                        ):
                            local.setdefault(t.value.id, []).append((t.slice, n.value))
            for n in ast.walk(fn):
                if not (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "async_fire"
                    and n.args
                    and isinstance(n.args[0], ast.Name)
                    and n.args[0].id.startswith("EVENT_")
                ):
                    continue
                arg = n.args[1] if len(n.args) > 1 else None
                if isinstance(arg, ast.Dict):
                    items = list(zip(arg.keys, arg.values, strict=True))
                else:
                    items = local.get(getattr(arg, "id", ""), [])
                if not items:
                    unresolved.append(f"{mod}:{n.lineno} {n.args[0].id}")
                keys = out.setdefault(getattr(const, n.args[0].id), {})
                for k, v in items:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        keys[k.value] = keys.get(k.value, False) or _is_rule_sensor(v)
    return out, unresolved


PAYLOADS, UNRESOLVED_FIRES = _payloads()


def _automations(node: yaml.Node):
    """Yield every mapping node that carries a trigger / triggers list."""
    if isinstance(node, yaml.SequenceNode):
        for child in node.value:
            yield from _automations(child)
    elif isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if k.value in ("trigger", "triggers") and not isinstance(
                v, yaml.ScalarNode
            ):
                yield node, v
                break
        for _, child in node.value:
            yield from _automations(child)


def _trigger_events(trig: yaml.Node) -> tuple[list[str], bool]:
    """(resolved EG event types, saw only non-EG event_type triggers)."""
    events: list[str] = []
    foreign = False
    stack = [trig]
    while stack:
        n = stack.pop()
        if isinstance(n, yaml.SequenceNode):
            stack += n.value
        elif isinstance(n, yaml.MappingNode):
            for k, v in n.value:
                if not isinstance(v, yaml.ScalarNode):
                    stack.append(v)
                elif k.value == "event_type":
                    if v.value.startswith(f"{const.DOMAIN}_"):
                        events.append(v.value)
                    else:
                        foreign = True
                elif k.value in ("trigger", "platform") and v.value.startswith(PREFIX):
                    key = v.value.removeprefix(PREFIX)
                    events.append(TRIGGER_TYPE_EVENT.get(key, v.value))
    return events, foreign and not events


def _field_refs() -> list:
    out = []
    for doc, base, body in _blocks():
        lines = body.splitlines()
        claimed: set[int] = set()
        try:
            nodes = list(yaml.compose_all(body))
        except yaml.YAMLError:
            continue  # reported by test_doc_yaml_parses
        for root in nodes:
            for auto, trig in _automations(root):
                events, foreign = _trigger_events(trig)
                for i in range(auto.start_mark.line, auto.end_mark.line + 1):
                    if i in claimed or i >= len(lines):
                        continue
                    claimed.add(i)
                    for m in FIELD_REF.finditer(lines[i]):
                        if foreign:
                            continue
                        field = next(g for g in m.groups() if g)
                        out.append(
                            pytest.param(
                                field,
                                tuple(events),
                                _is_optional(m),
                                lines[i].strip(),
                                id=f"{doc}:{base + i}:{field}",
                            )
                        )
        for i, line in enumerate(lines):
            if i not in claimed:
                for m in FIELD_REF.finditer(line):
                    field = next(g for g in m.groups() if g)
                    out.append(
                        pytest.param(
                            field,
                            (),
                            _is_optional(m),
                            line.strip(),
                            id=f"{doc}:{base + i}:{field}",
                        )
                    )
    return out


@pytest.mark.parametrize(
    ("line", "optional"),
    [
        ("{{ trigger.event_data.target_entity_id | default(x) }}", True),
        ("{{ trigger.event_data.target_entity_id|default('-') }}", True),
        ("{{ trigger.event_data.get('target_entity_id', x) }}", True),
        ("{{ trigger.event_data.target_entity_id }}", False),
        ("{{ trigger.event_data.target_entity_id | upper }}", False),
        ("{{ trigger.event_data.get('target_entity_id') }}", False),
        ("{{ trigger.event_data['target_entity_id'] }}", False),
    ],
)
def test_fallback_marks_field_optional(line: str, optional: bool) -> None:
    assert _is_optional(FIELD_REF.search(line)) is optional


def test_every_event_has_payload_keys() -> None:
    assert not UNRESOLVED_FIRES, (
        f"async_fire payload not statically resolvable: {UNRESOLVED_FIRES}"
    )
    assert {e: bool(PAYLOADS.get(e)) for e in EVENT_TYPES} == dict.fromkeys(
        EVENT_TYPES, True
    )


@pytest.mark.parametrize(("field", "events", "optional", "text"), _field_refs())
def test_doc_event_field_exists(
    field: str, events: tuple[str, ...], optional: bool, text: str
) -> None:
    unknown = [e for e in events if e not in PAYLOADS]
    if not events or unknown:
        pytest.fail(f"cannot resolve event {unknown or ''} for `{field}`:\n  {text}")
    missing = [e for e in events if field not in PAYLOADS[e]]
    if optional and len(missing) < len(events):
        events = tuple(e for e in events if e not in missing)
        missing = []
    assert not missing, (
        f"`{field}` is not in the payload of {missing}; "
        f"keys: {sorted(PAYLOADS[missing[0]])}\n  {text}"
    )
    assert not all(PAYLOADS[e][field] for e in events), (
        f"`{field}` on {list(events)} is the rule's status sensor "
        f"({RULE_SENSOR_CALL}()), not the target; use `target_entity_id`\n  {text}"
    )


# Rule entity ids: HA builds a has_entity_name entity's object id from the
# device name + the ENGLISH entity name (translations/en.json), not from the
# translation_key. Every `<domain>.<rule>_<suffix>` placeholder in the docs
# must therefore equal `<domain>.<rule>_` + slugify(en name).
RULE_ENTITY_REF = re.compile(
    r"\b(binary_sensor|button|number|sensor|switch)\.<[a-z_]+>_([a-z0-9_]+)"
)


def _rule_entity_ids() -> set[str]:
    from homeassistant.util import slugify

    en = json.loads((PKG / "translations" / "en.json").read_text(encoding="utf-8"))
    return {
        f"{platform}.{slugify(spec['name'])}"
        for platform, keys in en["entity"].items()
        for spec in keys.values()
        if "name" in spec
    }


def _rule_entity_refs() -> list[tuple[str, str]]:
    out = []
    for doc in DOCS:
        for n, line in enumerate(
            (ROOT / doc).read_text(encoding="utf-8").splitlines(), 1
        ):
            out += [
                (f"{m[1]}.{m[2]}", f"{doc}:{n}") for m in RULE_ENTITY_REF.finditer(line)
            ]
    return out


def test_rule_entity_refs_found() -> None:
    assert len(_rule_entity_refs()) > 10


@pytest.mark.parametrize(("ref", "where"), _rule_entity_refs())
def test_doc_rule_entity_id_matches_en_name(ref: str, where: str) -> None:
    assert ref in _rule_entity_ids(), f"{where}: {ref} is not a real rule entity id"
