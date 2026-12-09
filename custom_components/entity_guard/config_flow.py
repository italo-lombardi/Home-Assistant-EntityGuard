"""Config and options flow for the Entity Guard integration."""

from __future__ import annotations

import logging
import math
import uuid
from typing import Any

import voluptuous as vol
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.light import (
    brightness_supported,
    color_supported,
    color_temp_supported,
)
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.water_heater import WaterHeaterEntityFeature
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    ATTR_SUPPORTED_FEATURES,
    STATE_UNAVAILABLE,
)
from homeassistant.core import callback
from homeassistant.helpers import selector, translation

from .const import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_PERCENTAGE,
    ATTR_RGB_COLOR,
    ATTR_TEMPERATURE,
    ATTR_VOLUME_LEVEL,
    ATTRIBUTE_DISPLAY_NAMES,
    ATTRIBUTES_BY_DOMAIN,
    COLOR_ATTRIBUTES,
    CONF_ADD_DEBOUNCE,
    CONF_ADD_FLAGS,
    CONF_ATTRIBUTE,
    CONF_CUSTOM_RATE_LIMIT,
    CONF_DEBOUNCE_ENABLED,
    CONF_DEBOUNCE_SECONDS,
    CONF_DELAY_OFF_SECONDS,
    CONF_DELAY_ON_SECONDS,
    CONF_DELAY_SECONDS,
    CONF_ENTRY_TYPE,
    CONF_FLAG_ENTITY,
    CONF_FLAG_MATCH_STATE,
    CONF_FLAGS,
    CONF_FOLLOW_INVERT,
    CONF_MAX_ENFORCEMENTS_PER_MINUTE,
    CONF_MODE,
    CONF_OPERATOR,
    CONF_RATE_LIMIT_ENABLED,
    CONF_RULE_ID,
    CONF_RULE_NAME,
    CONF_SAFETY_ACKNOWLEDGED,
    CONF_SAFETY_ACKNOWLEDGED_DOMAINS,
    CONF_SOURCE_ATTRIBUTE,
    CONF_SOURCE_ENTITY,
    CONF_SOURCE_VALUE_FROM,
    CONF_TARGET_ENTITIES,
    CONF_TARGET_STATE,
    CONF_TARGET_VALUE,
    CONF_THRESHOLD,
    CONF_TRIGGER_STATES,
    CONF_VERIFY_ENABLED,
    DEFAULT_DEBOUNCE_ENABLED,
    DEFAULT_DEBOUNCE_SECONDS,
    DEFAULT_DELAY_SECONDS,
    DEFAULT_LOOP_SUPPRESS_MINUTES,
    DEFAULT_MAX_ENFORCEMENTS_PER_MINUTE,
    DEFAULT_TARGET_STATE,
    DEFAULT_TRIGGER_STATES,
    DOMAIN,
    DOMAIN_STATE_OPTIONS,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_RULE,
    FALLBACK_STATE_OPTIONS,
    FORBIDDEN_STATES,
    MAX_COLOR_TEMP_KELVIN,
    MAX_DEBOUNCE_SECONDS,
    MAX_DELAY_SECONDS,
    MAX_RATE_LIMIT,
    MIN_COLOR_TEMP_KELVIN,
    MIN_DEBOUNCE_SECONDS,
    MIN_DELAY_SECONDS,
    MIN_RATE_LIMIT,
    MODE_DYNAMIC_ATTRIBUTE,
    MODE_DYNAMIC_STATE,
    MODE_FIXED_ATTRIBUTE,
    MODE_FIXED_STATE,
    SAFETY_DOMAINS,
    SOURCE_VALUE_FROM_ATTRIBUTE,
    SOURCE_VALUE_FROM_STATE,
    SUPPORTED_OPERATORS,
    TARGET_DOMAINS,
    has_safety_target,
)

_LOGGER = logging.getLogger(__name__)


# F-068: the summary / current-state lines are translated per line. Each line is
# an `exceptions.<key>.message` template in strings.json (the one category HA
# lets an integration fill with free-form text) whose {placeholders} are raw
# values only. HA gives a flow handler no per-user language, so the lines follow
# the SYSTEM language (hass.config.language), English where a key is missing; the
# step's own static text follows the user's profile language. ponytail: a user
# whose profile language differs from the system's sees the system language here.
_TEXT_PREFIX = f"component.{DOMAIN}.exceptions."


async def _flow_texts(hass: Any) -> dict[str, str]:
    """Return the flow-line templates for the system language (en fallback)."""
    return await translation.async_get_translations(
        hass, hass.config.language, "exceptions", [DOMAIN]
    )


def _t(texts: dict[str, str], key: str, **placeholders: Any) -> str:
    """Format the line template `key` with raw values."""
    return texts[f"{_TEXT_PREFIX}{key}.message"].format(**placeholders)


def _current_state_hint(hass: Any, entity_id: str | None, texts: dict[str, str]) -> str:
    """Return the 'entity_id is currently: <state>' line, or empty without an entity."""
    if not entity_id or hass is None:
        return ""
    state = hass.states.get(entity_id)
    if state is None:
        return _t(texts, "state_hint_missing", entity_id=entity_id)
    return _t(texts, "state_hint", entity_id=entity_id, state=state.state)


def _rule_name_taken(
    hass_entries: list[ConfigEntry], name: str, ignore_entry_id: str | None = None
) -> bool:
    """Return True if another rule entry already owns ``name``."""
    lowered = name.strip().lower()
    for entry in hass_entries:
        if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_RULE:
            continue
        if ignore_entry_id is not None and entry.entry_id == ignore_entry_id:
            continue
        # Read the merged view: a rename is persisted to entry.options (the runtime
        # source of truth), leaving the original name in entry.data. Reading data
        # alone would compare against the stale pre-rename name.
        merged = {**entry.data, **(entry.options or {})}
        if str(merged.get(CONF_RULE_NAME, entry.title)).strip().lower() == lowered:
            return True
    return False


def _build_summary(
    data: dict[str, Any], texts: dict[str, str], hass: Any = None
) -> str:
    """Build the markdown preview shown before saving.

    ``texts`` are the translated line templates (_flow_texts). ``hass`` is
    optional; when supplied, target entity ids are decorated with their friendly
    names from the state machine.
    """

    def _label(entity_id: str) -> str:
        if hass is None:
            return f"`{entity_id}`"
        state = hass.states.get(entity_id)
        friendly = state.attributes.get("friendly_name") if state else None
        if friendly and friendly != entity_id:
            return f"{friendly} (`{entity_id}`)"
        return f"`{entity_id}`"

    lines: list[str] = []
    lines.append(_t(texts, "summary_name", name=data.get(CONF_RULE_NAME, "")))

    targets = data.get(CONF_TARGET_ENTITIES, [])
    if len(targets) == 1:
        lines.append(_t(texts, "summary_target", target=_label(targets[0])))
    else:
        lines.append(_t(texts, "summary_targets"))
        lines.extend(f"  - {_label(t)}" for t in targets)

    mode = data.get(CONF_MODE)
    if mode == MODE_FIXED_STATE:
        triggers = ", ".join(f"`{t}`" for t in data.get(CONF_TRIGGER_STATES, []))
        lines.append(
            _t(
                texts,
                "summary_rule_fixed_state",
                triggers=triggers,
                target_state=data.get(CONF_TARGET_STATE, ""),
            )
        )
    elif mode == MODE_DYNAMIC_STATE:
        source = _label(data.get(CONF_SOURCE_ENTITY, ""))
        if data.get(CONF_SOURCE_VALUE_FROM) == SOURCE_VALUE_FROM_ATTRIBUTE:
            source = f"{source}.{data.get(CONF_SOURCE_ATTRIBUTE, '')}"
        key = (
            "summary_rule_follow_invert"
            if data.get(CONF_FOLLOW_INVERT)
            else "summary_rule_follow_mirror"
        )
        lines.append(_t(texts, key, source=source))
    elif mode == MODE_DYNAMIC_ATTRIBUTE:
        source = _label(data.get(CONF_SOURCE_ENTITY, ""))
        if data.get(CONF_SOURCE_VALUE_FROM) == SOURCE_VALUE_FROM_ATTRIBUTE:
            source = f"{source}.{data.get(CONF_SOURCE_ATTRIBUTE, '')}"
        else:
            source = f"{source}.state"
        lines.append(
            _t(
                texts,
                "summary_rule_follow_attribute",
                attribute=data.get(CONF_ATTRIBUTE, ""),
                source=source,
            )
        )
    elif mode == MODE_FIXED_ATTRIBUTE:
        attribute = data.get(CONF_ATTRIBUTE)
        if _is_color_attribute(attribute):
            lines.append(
                _t(
                    texts,
                    "summary_rule_color",
                    attribute=attribute,
                    target_value=data.get(CONF_TARGET_VALUE),
                )
            )
        else:
            lines.append(
                _t(
                    texts,
                    "summary_rule_clamp",
                    attribute=attribute,
                    operator=data.get(CONF_OPERATOR),
                    threshold=data.get(CONF_THRESHOLD),
                    target_value=data.get(CONF_TARGET_VALUE),
                )
            )

    def _delay_line(key: str, seconds: Any) -> str:
        return _t(texts, key + ("_immediate" if seconds == 0 else ""), delay=seconds)

    if mode == MODE_DYNAMIC_STATE:
        # Per-direction delays. Fall back to the shared delay when a direction is
        # unset (mirrors RuleConfig.effective_delay).
        shared = data.get(CONF_DELAY_SECONDS, 0)
        lines.append(
            _delay_line("summary_delay_on", data.get(CONF_DELAY_ON_SECONDS, shared))
        )
        lines.append(
            _delay_line("summary_delay_off", data.get(CONF_DELAY_OFF_SECONDS, shared))
        )
    else:
        lines.append(_delay_line("summary_delay", data.get(CONF_DELAY_SECONDS, 0)))

    flags = data.get(CONF_FLAGS, [])
    if flags:
        lines.append(_t(texts, "summary_conditions"))
        lines.extend(
            f"  - {_label(f[CONF_FLAG_ENTITY])} = `{f[CONF_FLAG_MATCH_STATE]}`"
            for f in flags
        )
    else:
        lines.append(_t(texts, "summary_conditions_none"))

    if data.get(CONF_DEBOUNCE_ENABLED):
        lines.append(
            _t(texts, "summary_debounce", seconds=data.get(CONF_DEBOUNCE_SECONDS))
        )
    else:
        lines.append(_t(texts, "summary_debounce_off"))

    rate = data.get(CONF_MAX_ENFORCEMENTS_PER_MINUTE)
    if rate and rate > 0:
        lines.append(
            _t(
                texts,
                "summary_loop",
                minutes=DEFAULT_LOOP_SUPPRESS_MINUTES,
                rate=rate,
            )
        )
    else:
        lines.append(_t(texts, "summary_loop_off"))

    if data.get(CONF_SAFETY_ACKNOWLEDGED):
        lines.append(_t(texts, "summary_safety"))

    if data.get(CONF_VERIFY_ENABLED):
        lines.append(_t(texts, "summary_verify"))

    return "\n\n".join(lines)


def _delay_selector() -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=MIN_DELAY_SECONDS,
            max=MAX_DELAY_SECONDS,
            step=1,
            unit_of_measurement="seconds",
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _coerce_delay(raw: Any) -> int | None:
    """Cast a delay-seconds form value to a valid bounded int. Returns None on bad input."""
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return None
    if value < MIN_DELAY_SECONDS or value > MAX_DELAY_SECONDS:
        return None
    return value


def _debounce_selector() -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=MIN_DEBOUNCE_SECONDS,
            max=MAX_DEBOUNCE_SECONDS,
            step=1,
            unit_of_measurement="seconds",
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _rate_selector() -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=MIN_RATE_LIMIT,
            max=MAX_RATE_LIMIT,
            step=1,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _number_selector() -> selector.NumberSelector:
    # Threshold/target_value: unbounded numeric input — engine clamps domain-specifically.
    return selector.NumberSelector(
        selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX, step="any")
    )


# Settable range per numeric attribute. A pre-fill carried over from another
# attribute (brightness 128 -> fan percentage) is clamped into it, like kelvin.
# temperature is absent on purpose: its range depends on the device.
_ATTRIBUTE_RANGES: dict[str, tuple[float, float]] = {
    ATTR_BRIGHTNESS: (0, 255),
    ATTR_PERCENTAGE: (0, 100),
    ATTR_VOLUME_LEVEL: (0, 1),
}


def _finite_number(value: Any) -> bool:
    """True for a real, finite int/float (not bool, NaN or inf)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _rgb_color_selector() -> selector.ColorRGBSelector:
    return selector.ColorRGBSelector()


def _color_temp_kelvin_selector() -> selector.ColorTempSelector:
    return selector.ColorTempSelector(
        selector.ColorTempSelectorConfig(
            unit=selector.ColorTempSelectorUnit.KELVIN,
            min=MIN_COLOR_TEMP_KELVIN,
            max=MAX_COLOR_TEMP_KELVIN,
        )
    )


def _is_color_attribute(attribute: Any) -> bool:
    """Return True when the attribute uses match-style color enforcement."""
    return attribute in COLOR_ATTRIBUTES


def _coerce_rgb_color(raw: Any) -> list[int] | None:
    """Validate and normalize an RGB selector value."""
    try:
        return _rgb_color_selector()(raw)
    except vol.Invalid:
        return None


def _coerce_color_temp_kelvin(raw: Any) -> int | None:
    """Validate and normalize a Kelvin selector value."""
    try:
        return int(_color_temp_kelvin_selector()(raw))
    except vol.Invalid:
        return None


def _features(attrs: Any) -> int:
    return attrs.get(ATTR_SUPPORTED_FEATURES) or 0


# (domain, attribute-or-state) -> does this device's state attributes allow it?
# Mirrors the feature HA requires for the service Entity Guard would call (NEW-2,
# S12). Anything not listed needs no capability.
_FOLLOW_ON_OFF = "follow_on_off"  # key: Follow drives the target both ways
_CLIMATE_ON_OFF = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
_CAPABILITY: dict[tuple[str, str], Any] = {
    ("fan", ATTR_PERCENTAGE): lambda a: _features(a) & FanEntityFeature.SET_SPEED,
    ("light", ATTR_BRIGHTNESS): lambda a: brightness_supported(
        a.get("supported_color_modes")
    ),
    ("light", ATTR_RGB_COLOR): lambda a: color_supported(
        a.get("supported_color_modes")
    ),
    ("light", ATTR_COLOR_TEMP_KELVIN): lambda a: color_temp_supported(
        a.get("supported_color_modes")
    ),
    ("media_player", ATTR_VOLUME_LEVEL): lambda a: (
        _features(a) & MediaPlayerEntityFeature.VOLUME_SET
    ),
    ("climate", ATTR_TEMPERATURE): lambda a: (
        _features(a) & ClimateEntityFeature.TARGET_TEMPERATURE
    ),
    ("water_heater", ATTR_TEMPERATURE): lambda a: (
        _features(a) & WaterHeaterEntityFeature.TARGET_TEMPERATURE
    ),
    # climate "off" → climate.turn_off; water_heater "off" → water_heater.turn_off
    ("climate", "off"): lambda a: _features(a) & ClimateEntityFeature.TURN_OFF,
    ("water_heater", "off"): lambda a: _features(a) & WaterHeaterEntityFeature.ON_OFF,
    # Follow on/off → homeassistant.turn_on/off: both directions must work (S12).
    ("climate", _FOLLOW_ON_OFF): lambda a: (
        (_features(a) & _CLIMATE_ON_OFF) == _CLIMATE_ON_OFF
    ),
    ("water_heater", _FOLLOW_ON_OFF): lambda a: (
        _features(a) & WaterHeaterEntityFeature.ON_OFF
    ),
}


def _capable(hass: Any, entity_id: str, domain: str, key: str) -> bool:
    """Can this device do ``key``? A target with no state yet / unavailable (no
    capability attributes to judge) keeps the domain-level offer."""
    need = _CAPABILITY.get((domain, key))
    state = hass.states.get(entity_id) if need and hass else None
    if state is None or state.state == STATE_UNAVAILABLE:
        return True
    return bool(need(state.attributes))


def _states_for_entities(entities: list[str], hass: Any = None) -> list[str]:
    """Union of typical state values across the domains of the given entities.

    Order: preserves first-seen domain ordering, dedupes across domains. Falls back
    to ['on','off'] if no recognized domain. Custom states still allowed via
    custom_value=True on the selector. With ``hass`` (target-state picker only),
    a state the device can't be told to reach is dropped (S12).
    """
    seen: dict[str, None] = {}
    for entity_id in entities:
        domain = entity_id.split(".", 1)[0]
        for state in DOMAIN_STATE_OPTIONS.get(domain, []):
            if _capable(hass, entity_id, domain, state):
                seen.setdefault(state, None)
    if not seen:
        return list(FALLBACK_STATE_OPTIONS)
    return list(seen.keys())


def _default_target_state(options: list[str]) -> str:
    """Pre-filled target state: `off`, unless the capability filter dropped it
    (climate without TURN_OFF, water_heater without ON_OFF) — then the first
    state the device can reach, never an impossible pre-selection. ``options`` is
    never empty (_states_for_entities falls back to on/off)."""
    return DEFAULT_TARGET_STATE if DEFAULT_TARGET_STATE in options else options[0]


def _attributes_for_entities(
    entities: list[str], hass: Any = None, keep: str | None = None
) -> list[str]:
    """Union of supported attributes across the given entities.

    Empty when no target domain has an attribute service (switch, cover, lock, …):
    attribute modes reject such targets (_target_mode_error, F-014). With ``hass``,
    an attribute no target device supports is dropped (NEW-2) — except ``keep``,
    a saved rule's own attribute, which stays offered while its domain supports it.
    """
    seen: dict[str, None] = {}
    for entity_id in entities:
        domain = entity_id.split(".", 1)[0]
        for attr in ATTRIBUTES_BY_DOMAIN.get(domain, []):
            if attr == keep or _capable(hass, entity_id, domain, attr):
                seen.setdefault(attr, None)
    return list(seen.keys())


def _target_mode_error(
    rule: dict[str, Any], entities: list[str], hass: Any = None
) -> str | None:
    """Can ``rule``'s mode drive this target list? One check for every step that
    sets targets — create rule step and options edit_entities (F-014/F-015).

    - follow modes: the stored source must not be one of the targets.
    - Follow (dynamic_state): every target must be able to turn both on and off
      (climate TURN_ON+TURN_OFF, water_heater ON_OFF — S12).
    - attribute modes: some target must support a settable attribute
      (attribute_invalid_for_target), and the stored attribute (edit) must still be
      supported by the new targets (stored_attribute_unsupported — edit_entities
      redirects to the attribute choice instead of rejecting, F-015).
    """
    mode = rule.get(CONF_MODE)
    source = rule.get(CONF_SOURCE_ENTITY)
    if mode in (MODE_DYNAMIC_STATE, MODE_DYNAMIC_ATTRIBUTE) and source:
        if err := _validate_source_target(source, entities):
            return err[CONF_SOURCE_ENTITY]
    if mode == MODE_DYNAMIC_STATE and not all(
        _capable(hass, e, e.split(".", 1)[0], _FOLLOW_ON_OFF) for e in entities
    ):
        return "follow_target_no_on_off"
    if mode in (MODE_FIXED_ATTRIBUTE, MODE_DYNAMIC_ATTRIBUTE):
        attrs = _attributes_for_entities(entities, hass, rule.get(CONF_ATTRIBUTE))
        if not attrs:
            return "attribute_invalid_for_target"
        if (stored := rule.get(CONF_ATTRIBUTE)) and stored not in attrs:
            return "stored_attribute_unsupported"
    return None


def _safety_domains(entities: list[str]) -> set[str]:
    """Safety-sensitive domains present in a target list."""
    return {d for e in entities if (d := e.split(".", 1)[0]) in SAFETY_DOMAINS}


def _acknowledged_safety_domains(rule: dict[str, Any]) -> set[str]:
    """Safety domains the user already acknowledged for this rule (SAFE-1).

    Rules saved before per-domain tracking only carry the bool: their CURRENT
    safety domains count as acknowledged, so an upgrade never re-prompts.
    """
    if CONF_SAFETY_ACKNOWLEDGED_DOMAINS in rule:
        return set(rule[CONF_SAFETY_ACKNOWLEDGED_DOMAINS])
    if rule.get(CONF_SAFETY_ACKNOWLEDGED):
        return _safety_domains(rule.get(CONF_TARGET_ENTITIES, []))
    return set()


def _attribute_schema(
    current_attr: str | None,
    *,
    target_value_default: Any = None,
    threshold_default: Any = 0,
    operator_default: str | None = None,
    delay_default: int = DEFAULT_DELAY_SECONDS,
) -> vol.Schema:
    """Build the attribute-mode form schema for numeric or color attributes."""
    schema: dict[Any, Any] = {}

    if current_attr == ATTR_RGB_COLOR:
        rgb_default = (
            target_value_default
            if isinstance(target_value_default, (list, tuple))
            and len(target_value_default) == 3
            else [255, 255, 255]
        )
        schema[vol.Required(CONF_TARGET_VALUE, default=rgb_default)] = (
            _rgb_color_selector()
        )
    elif current_attr == ATTR_COLOR_TEMP_KELVIN:
        # A numeric target from another attribute (brightness 128) is clamped
        # into the selector's range so the untouched form stays valid.
        kelvin_default = (
            max(
                MIN_COLOR_TEMP_KELVIN,
                min(MAX_COLOR_TEMP_KELVIN, int(target_value_default)),
            )
            if _finite_number(target_value_default)
            else 2700
        )
        schema[vol.Required(CONF_TARGET_VALUE, default=kelvin_default)] = (
            _color_temp_kelvin_selector()
        )
    else:
        schema[
            vol.Required(
                CONF_OPERATOR, default=operator_default or SUPPORTED_OPERATORS[0]
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=SUPPORTED_OPERATORS,
                translation_key="operator",
            )
        )

        # A color rule switched to a numeric attribute stores threshold None and a
        # list/int target: only real numbers pre-fill, else 0 (F-042). A number
        # from another attribute is clamped into this attribute's range.
        low, high = _ATTRIBUTE_RANGES.get(current_attr or "", (-math.inf, math.inf))

        def _num(v: Any) -> Any:
            return max(low, min(high, v)) if _finite_number(v) else 0

        schema[vol.Required(CONF_THRESHOLD, default=_num(threshold_default))] = (
            _number_selector()
        )
        schema[vol.Required(CONF_TARGET_VALUE, default=_num(target_value_default))] = (
            _number_selector()
        )

    schema[vol.Required(CONF_DELAY_SECONDS, default=delay_default)] = _delay_selector()
    return vol.Schema(schema)


def _attribute_choice_schema(attr_options: list[str], current_attr: str) -> vol.Schema:
    """Build the attribute-selection form schema."""
    return vol.Schema(
        {
            vol.Required(CONF_ATTRIBUTE, default=current_attr): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=attr_options,
                    translation_key="attribute",
                )
            )
        }
    )


# Sentinel option for dynamic_attribute's "read the source's state" choice. A valid
# slug (no leading/trailing underscore — Hassfest requirement).
SOURCE_VALUE_FROM_OPTIONS = [SOURCE_VALUE_FROM_STATE, SOURCE_VALUE_FROM_ATTRIBUTE]


def _target_selector(exclude: str | None = None) -> selector.EntitySelector:
    """Multi-entity target selector, filtered to drivable domains.

    Read-only domains (binary_sensor, sensor, person, device_tracker, …) are not
    in TARGET_DOMAINS, so the picker never offers — and the selector's own submit
    validation rejects — an entity the engine could only skip (no_service_mapping).
    ``exclude`` hides a follow rule's source from its own target picker (F-015).
    """
    cfg: dict[str, Any] = {"multiple": True, "domain": TARGET_DOMAINS}
    if exclude:
        cfg["exclude_entities"] = [exclude]
    return selector.EntitySelector(selector.EntitySelectorConfig(**cfg))


def _source_selector(exclude_targets: list[str] | None) -> selector.EntitySelector:
    """Single-entity source selector, excluding the rule's target entities.

    Excluding the targets (SPEC §9) stops a target being picked as its own source;
    the params-step validators (_validate_source_target) re-check the pair on
    submit, and options edit_entities re-checks it via _target_mode_error.
    """
    cfg: dict[str, Any] = {}
    if exclude_targets:
        cfg["exclude_entities"] = exclude_targets
    return selector.EntitySelector(selector.EntitySelectorConfig(**cfg))


def _source_value_from_field(
    default: str = SOURCE_VALUE_FROM_STATE,
) -> dict[Any, Any]:
    """Shared first-step field: where to read the live value (state|attribute).

    The attribute NAME is not collected here — when the user picks 'attribute',
    the flow advances to a second screen that lists the source's live attributes
    to follow (_source_attribute_pick_schema). Edit steps pass the stored value as
    ``default`` so an unchanged submit keeps an attribute-sourced rule (F-004)."""
    return {
        vol.Required(CONF_SOURCE_VALUE_FROM, default=default): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=SOURCE_VALUE_FROM_OPTIONS,
                translation_key="source_value_from",
            )
        ),
    }


# Attributes HA puts on most entities that are noise in a "pick a value to follow"
# list — hide them so the picker shows meaningful source values only.
_NOISE_SOURCE_ATTRIBUTES = frozenset(
    {
        "friendly_name",
        "supported_features",
        "icon",
        "entity_picture",
        "device_class",
        "attribution",
        "assumed_state",
        "restored",
        # Capability / enumeration attributes: describe what the entity CAN do,
        # not a current value to follow. (User flagged supported_color_modes.)
        "supported_color_modes",
        "color_mode",
        "effect_list",
        "min_color_temp_kelvin",
        "max_color_temp_kelvin",
        "min_mireds",
        "max_mireds",
    }
)

# Prefixes/suffixes marking capability/bound attrs (not followable current values).
_NOISE_ATTR_PREFIXES = ("supported_", "min_", "max_")
_NOISE_ATTR_SUFFIXES = ("_list",)


def _is_noise_attribute(name: str) -> bool:
    """True for capability/enumeration/bound attrs that aren't a followable value."""
    if name in _NOISE_SOURCE_ATTRIBUTES:
        return True
    return name.startswith(_NOISE_ATTR_PREFIXES) or name.endswith(_NOISE_ATTR_SUFFIXES)


def _prettify_attr_name(name: str) -> str:
    """Fallback label for an attribute key. The pick selector's translation_key
    localizes known attributes in the frontend; this English label (from
    ATTRIBUTE_DISPLAY_NAMES, else a prettified key, e.g. 'supported_color_modes'
    → 'Supported color modes') shows only where no translation exists."""
    return ATTRIBUTE_DISPLAY_NAMES.get(name) or name.replace("_", " ").capitalize()


def _friendly_name(hass: Any, entity_id: str | None) -> str:
    """Friendly name for an entity_id, falling back to the id (or '' if unset)."""
    if not entity_id:
        return ""
    if hass is None:
        return entity_id
    state = hass.states.get(entity_id)
    if state is None:
        return entity_id
    return state.attributes.get("friendly_name") or entity_id


def _source_attribute_options(
    hass: Any, source: str | None, current: str | None = None
) -> list[Any]:
    """Live attribute options for the pick step: one per meaningful source
    attribute. The option VALUE is the raw attribute key (what gets stored/read);
    the LABEL is the beautified name only — no current-value suffix, since off
    entities report None-valued attributes that read as noise ('Brightness (None)').
    Noise/capability attributes are hidden.

    ``current`` (the stored source_attribute, on edit) is injected as a synthetic
    option when it is not among the live attributes — e.g. the source is offline
    and reports none. This preserves the stored value in the LIST without
    custom_value (LIST and custom_value conflict in HA — the latter forces a
    dropdown), so an offline-source edit keeps the attribute selectable/preselected
    (SPEC/-89 edge #4). Empty result → the params step rejects 'attribute' with
    source_has_no_attributes (_validate_value_from), so the pick step never opens
    with an empty list."""
    state = hass.states.get(source) if source and hass is not None else None
    options = (
        [
            selector.SelectOptionDict(value=name, label=_prettify_attr_name(name))
            for name in state.attributes
            if not _is_noise_attribute(name)
        ]
        if state is not None
        else []
    )
    if current and not any(o["value"] == current for o in options):
        options.append(
            selector.SelectOptionDict(value=current, label=_prettify_attr_name(current))
        )
    return options


def _source_attribute_pick_schema(
    options: list[Any], current: str | None
) -> vol.Schema:
    """Second-step schema: pick one of the source's live attributes. Options carry
    beautified SelectOptionDict labels, mode=LIST (radio, all options visible —
    consistent with the fixed/dynamic target-attribute pickers and the mode
    selector). Each radio shows its label ('Brightness').

    No custom_value: HA ignores mode=LIST when custom_value is set (forces a
    dropdown), so the offline-edit case is handled by injecting the stored
    attribute as a synthetic option in _source_attribute_options instead."""
    return vol.Schema(
        {
            vol.Required(
                CONF_SOURCE_ATTRIBUTE,
                **({"default": current} if current else {}),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.LIST,
                    # Known attributes resolve via selector.attribute.options (the
                    # frontend prefers the translation over the explicit label);
                    # live/unknown attributes keep the prettified label.
                    translation_key="attribute",
                )
            )
        }
    )


def _dynamic_state_schema(
    *,
    exclude_targets: list[str] | None = None,
    source_default: str | None = None,
    invert_default: bool = False,
    delay_on_default: int = DEFAULT_DELAY_SECONDS,
    delay_off_default: int = DEFAULT_DELAY_SECONDS,
    value_from_default: str = SOURCE_VALUE_FROM_STATE,
) -> vol.Schema:
    """dynamic_state first-step schema: source + invert + value-from + per-direction
    delays. One delay for driving the target ON, one for OFF (dynamic_state only).
    When value-from is attribute, the flow advances to the attribute pick step."""
    return vol.Schema(
        {
            vol.Required(
                CONF_SOURCE_ENTITY,
                **({"default": source_default} if source_default else {}),
            ): _source_selector(exclude_targets),
            vol.Required(
                CONF_FOLLOW_INVERT, default=invert_default
            ): selector.BooleanSelector(),
            **_source_value_from_field(value_from_default),
            vol.Required(
                CONF_DELAY_ON_SECONDS, default=delay_on_default
            ): _delay_selector(),
            vol.Required(
                CONF_DELAY_OFF_SECONDS, default=delay_off_default
            ): _delay_selector(),
        }
    )


def _dynamic_attribute_schema(
    attr_options: list[str],
    *,
    exclude_targets: list[str] | None = None,
    source_default: str | None = None,
    target_attribute_default: str | None = None,
    delay_default: int = DEFAULT_DELAY_SECONDS,
    value_from_default: str = SOURCE_VALUE_FROM_STATE,
) -> vol.Schema:
    """dynamic_attribute first-step schema: target attribute + delay + source +
    value-from. When value-from is attribute, the flow advances to the attribute
    pick step. Raw copy — no operator/threshold/target_value.

    Field order (user-requested): target attribute, delay, source entity, read
    value from. HA renders fields in schema insertion order.
    """
    target_default = (
        target_attribute_default
        if target_attribute_default in attr_options
        else (attr_options[0] if attr_options else None)
    )
    schema: dict[Any, Any] = {
        vol.Required(CONF_ATTRIBUTE, default=target_default): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=attr_options,
                translation_key="attribute",
                mode=selector.SelectSelectorMode.LIST,
            )
        ),
        vol.Required(CONF_DELAY_SECONDS, default=delay_default): _delay_selector(),
        vol.Required(
            CONF_SOURCE_ENTITY,
            **({"default": source_default} if source_default else {}),
        ): _source_selector(exclude_targets),
        **_source_value_from_field(value_from_default),
    }
    return vol.Schema(schema)


def _validate_source_target(source: str | None, targets: list[str]) -> dict[str, str]:
    """Shared source checks for both dynamic modes: source set + not a target."""
    if not source:
        return {CONF_SOURCE_ENTITY: "empty_source_entity"}
    if source in targets:
        return {CONF_SOURCE_ENTITY: "source_in_targets"}
    return {}


def _validate_dynamic_state(source: str | None, targets: list[str]) -> dict[str, str]:
    """Validate dynamic_state first step: source set + not a target. The attribute
    name (when reading from an attribute) is collected on the pick step."""
    return _validate_source_target(source, targets)


def _validate_dynamic_attribute(
    source: str | None,
    targets: list[str],
    target_attribute: str | None,
) -> dict[str, str]:
    """Validate dynamic_attribute first step (structural only — the live value is
    not type-checked at config time; that degrades as a clean enforce skip).

    - source set + not a target.
    - target_attribute valid for at least one target's domain.

    The source attribute name is collected on the pick step when reading from an
    attribute.
    """
    errors = _validate_source_target(source, targets)
    if target_attribute and target_attribute not in _attributes_for_entities(targets):
        errors[CONF_ATTRIBUTE] = "stored_attribute_unsupported"
    return errors


def _kept_source_attribute(rule: dict[str, Any], source: str | None) -> str | None:
    """Stored source_attribute, or None once the source changes (NEW-3)."""
    if source == rule.get(CONF_SOURCE_ENTITY):
        return rule.get(CONF_SOURCE_ATTRIBUTE)
    return None


def _validate_value_from(
    hass: Any, user_input: dict[str, Any], rule: dict[str, Any], source: str | None
) -> dict[str, str]:
    """Params-step gate (F-013): 'attribute' needs something on the pick screen —
    a live followable attribute or the stored one — else ask for State here.

    The stored attribute only counts while the source is unchanged (NEW-3): a new
    source must not inherit the old source's attribute."""
    if (
        source
        and user_input.get(CONF_SOURCE_VALUE_FROM) == SOURCE_VALUE_FROM_ATTRIBUTE
        and not _source_attribute_options(
            hass, source, _kept_source_attribute(rule, source)
        )
    ):
        return {CONF_SOURCE_VALUE_FROM: "source_has_no_attributes"}
    return {}


def _validate_source_attribute_pick(source_attribute: str | None) -> dict[str, str]:
    """Validate the attribute pick step: a source attribute must be chosen."""
    if not (source_attribute and source_attribute.strip()):
        return {CONF_SOURCE_ATTRIBUTE: "source_attribute_required"}
    return {}


def _trigger_states_selector(options: list[str]) -> selector.SelectSelector:
    """Multi-select trigger-states selector. custom_value lets users add unlisted states."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options or list(FALLBACK_STATE_OPTIONS),
            multiple=True,
            custom_value=True,
        )
    )


def _target_state_selector(options: list[str]) -> selector.SelectSelector:
    """Single-select target-state selector with custom_value fallback."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options or list(FALLBACK_STATE_OPTIONS),
            multiple=False,
            custom_value=True,
        )
    )


class EntityGuardConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config flow for Entity Guard."""

    VERSION = 2

    def __init__(self) -> None:
        """Initialize the flow."""
        self._rule_data: dict[str, Any] = {}
        self._flags: list[dict[str, str]] = []
        self._add_debounce: bool = False
        self._custom_rate_limit: bool = False

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """User-initiated entry: go straight into rule creation. Hub auto-created on first rule save."""
        return await self.async_step_rule(user_input)

    # ------------------------------------------------------------------ Hub (import-only)

    async def async_step_import(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Internal: create the singleton hub entry. Triggered when first rule is saved."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
                _LOGGER.debug("Hub import aborted: hub already exists")
                return self.async_abort(reason="single_instance_allowed")
        await self.async_set_unique_id(f"{DOMAIN}_hub")
        self._abort_if_unique_id_configured()
        _LOGGER.info("Creating hub config entry via import flow")
        # A recreated hub inherits the master state the deleted hub had (e.g. OFF
        # after panic_stop) instead of silently resetting to ON and enforcing.
        return self.async_create_entry(
            title="Entity Guard Hub",
            data={CONF_ENTRY_TYPE: ENTRY_TYPE_HUB},
            options={
                "master_enabled": bool((user_input or {}).get("master_enabled", True))
            },
        )

    # ------------------------------------------------------------------ Rule basics

    async def async_step_rule(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rule basics: name, target entities, mode."""
        errors: dict[str, str] = {}

        if user_input is not None:
            name = str(user_input[CONF_RULE_NAME]).strip()
            entities = user_input.get(CONF_TARGET_ENTITIES, [])

            if not name:
                errors[CONF_RULE_NAME] = "empty_rule_name"
            elif _rule_name_taken(self.hass.config_entries.async_entries(DOMAIN), name):
                _LOGGER.warning("Duplicate rule name attempted: %s", name)
                errors[CONF_RULE_NAME] = "name_already_exists"
            elif not entities:
                errors[CONF_TARGET_ENTITIES] = "empty_target_entities"
            elif err := _target_mode_error(
                {CONF_MODE: user_input[CONF_MODE]}, entities, self.hass
            ):
                errors[CONF_MODE] = err

            if not errors:
                # UUID created here, frozen for the lifetime of the entry.
                rule_uuid = str(uuid.uuid4())
                await self.async_set_unique_id(rule_uuid)
                self._abort_if_unique_id_configured()
                _LOGGER.debug(
                    "Rule basics validated: name=%s mode=%s entities=%s uuid=%s",
                    name,
                    user_input[CONF_MODE],
                    entities,
                    rule_uuid,
                )

                self._rule_data = {
                    CONF_ENTRY_TYPE: ENTRY_TYPE_RULE,
                    CONF_RULE_ID: rule_uuid,
                    CONF_RULE_NAME: name,
                    CONF_TARGET_ENTITIES: entities,
                    CONF_MODE: user_input[CONF_MODE],
                    CONF_FLAGS: [],
                }
                if user_input[CONF_MODE] == MODE_FIXED_STATE:
                    return await self.async_step_state()
                if user_input[CONF_MODE] == MODE_DYNAMIC_STATE:
                    return await self.async_step_dynamic_state_params()
                if user_input[CONF_MODE] == MODE_DYNAMIC_ATTRIBUTE:
                    return await self.async_step_dynamic_attribute_params()
                return await self.async_step_attribute()

        schema = vol.Schema(
            {
                vol.Required(CONF_RULE_NAME): str,
                vol.Required(CONF_TARGET_ENTITIES): _target_selector(),
                vol.Required(
                    CONF_MODE, default=MODE_FIXED_STATE
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            MODE_FIXED_STATE,
                            MODE_FIXED_ATTRIBUTE,
                            MODE_DYNAMIC_STATE,
                            MODE_DYNAMIC_ATTRIBUTE,
                        ],
                        translation_key="mode",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="rule", data_schema=schema, errors=errors)

    # ------------------------------------------------------------------ State mode

    async def async_step_state(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """State-mode step: trigger states, target state, delay."""
        errors: dict[str, str] = {}

        if user_input is not None:
            triggers = [t.strip() for t in user_input.get(CONF_TRIGGER_STATES, [])]
            target = str(user_input.get(CONF_TARGET_STATE, "")).strip()
            delay = _coerce_delay(user_input.get(CONF_DELAY_SECONDS))
            if not triggers:
                errors[CONF_TRIGGER_STATES] = "empty_trigger_states"
            elif any(t.lower() in FORBIDDEN_STATES for t in triggers):
                errors[CONF_TRIGGER_STATES] = "forbidden_state"
            elif not target:
                errors[CONF_TARGET_STATE] = "empty_target_state"
            elif target.lower() in FORBIDDEN_STATES:
                errors[CONF_TARGET_STATE] = "forbidden_state"
            elif target.lower() in [t.lower() for t in triggers]:
                errors[CONF_TARGET_STATE] = "target_in_triggers"
            elif delay is None:
                errors[CONF_DELAY_SECONDS] = "invalid_delay"
            else:
                self._rule_data[CONF_TRIGGER_STATES] = triggers
                self._rule_data[CONF_TARGET_STATE] = target
                self._rule_data[CONF_DELAY_SECONDS] = delay
                return await self.async_step_extras()

        targets = self._rule_data.get(CONF_TARGET_ENTITIES, [])
        state_options = _states_for_entities(targets)
        target_options = _states_for_entities(targets, self.hass)
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_TRIGGER_STATES, default=DEFAULT_TRIGGER_STATES
                ): _trigger_states_selector(state_options),
                vol.Required(
                    CONF_TARGET_STATE, default=_default_target_state(target_options)
                ): _target_state_selector(target_options),
                vol.Required(
                    CONF_DELAY_SECONDS, default=DEFAULT_DELAY_SECONDS
                ): _delay_selector(),
            }
        )
        return self.async_show_form(step_id="state", data_schema=schema, errors=errors)

    # ------------------------------------------------------------------ Attribute mode

    async def async_step_attribute(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Attribute-mode step: choose which attribute to enforce."""
        attr_options = _attributes_for_entities(
            self._rule_data.get(CONF_TARGET_ENTITIES, []), self.hass
        )
        # Non-empty: the rule step rejects targets without a settable attribute.
        current_attr = self._rule_data.get(CONF_ATTRIBUTE, attr_options[0])

        if user_input is not None:
            self._rule_data[CONF_ATTRIBUTE] = user_input[CONF_ATTRIBUTE]
            return await self.async_step_attribute_params()

        return self.async_show_form(
            step_id="attribute",
            data_schema=_attribute_choice_schema(attr_options, current_attr),
        )

    async def async_step_attribute_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Attribute-mode step: configure params for the chosen attribute."""
        errors: dict[str, str] = {}
        selected_attr = self._rule_data[CONF_ATTRIBUTE]  # set by the attribute step

        if user_input is not None:
            delay = _coerce_delay(user_input.get(CONF_DELAY_SECONDS))
            if delay is None:
                errors[CONF_DELAY_SECONDS] = "invalid_delay"
            elif selected_attr == ATTR_RGB_COLOR:
                target_value = _coerce_rgb_color(user_input.get(CONF_TARGET_VALUE))
                if target_value is None:
                    errors[CONF_TARGET_VALUE] = "invalid_rgb_color"
                else:
                    self._rule_data[CONF_OPERATOR] = None
                    self._rule_data[CONF_THRESHOLD] = None
                    self._rule_data[CONF_TARGET_VALUE] = target_value
                    self._rule_data[CONF_DELAY_SECONDS] = delay
                    return await self.async_step_extras()
            elif selected_attr == ATTR_COLOR_TEMP_KELVIN:
                target_value = _coerce_color_temp_kelvin(
                    user_input.get(CONF_TARGET_VALUE)
                )
                if target_value is None:
                    errors[CONF_TARGET_VALUE] = "invalid_color_temp_kelvin"
                else:
                    self._rule_data[CONF_OPERATOR] = None
                    self._rule_data[CONF_THRESHOLD] = None
                    self._rule_data[CONF_TARGET_VALUE] = target_value
                    self._rule_data[CONF_DELAY_SECONDS] = delay
                    return await self.async_step_extras()
            else:
                try:
                    threshold = float(user_input[CONF_THRESHOLD])
                    target_value = float(user_input[CONF_TARGET_VALUE])
                except (
                    TypeError,
                    ValueError,
                ):  # pragma: no cover — vol.Coerce(float) in schema prevents this
                    errors["base"] = "invalid_threshold"
                else:
                    self._rule_data[CONF_OPERATOR] = user_input[CONF_OPERATOR]
                    self._rule_data[CONF_THRESHOLD] = threshold
                    self._rule_data[CONF_TARGET_VALUE] = target_value
                    self._rule_data[CONF_DELAY_SECONDS] = delay
                    return await self.async_step_extras()

        return self.async_show_form(
            step_id="attribute_params",
            data_schema=_attribute_schema(
                selected_attr,
                target_value_default=self._rule_data.get(CONF_TARGET_VALUE),
                threshold_default=self._rule_data.get(CONF_THRESHOLD, 0),
                operator_default=self._rule_data.get(
                    CONF_OPERATOR, SUPPORTED_OPERATORS[0]
                ),
                delay_default=self._rule_data.get(
                    CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS
                ),
            ),
            errors=errors,
        )

    # ------------------------------------------------------------------ Dynamic state

    async def async_step_dynamic_state_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """dynamic_state first step: source + invert + value-from.

        Target on/off follows the source's state, or (value_from == attribute) a
        source attribute reduced to on/off, then XOR invert. Picking 'attribute'
        advances to the live attribute pick step.
        """
        errors: dict[str, str] = {}
        targets = self._rule_data.get(CONF_TARGET_ENTITIES, [])

        if user_input is not None:
            source = user_input.get(CONF_SOURCE_ENTITY)
            delay_on = _coerce_delay(user_input.get(CONF_DELAY_ON_SECONDS))
            delay_off = _coerce_delay(user_input.get(CONF_DELAY_OFF_SECONDS))
            errors = _validate_dynamic_state(source, targets)
            errors.update(
                _validate_value_from(self.hass, user_input, self._rule_data, source)
            )
            if delay_on is None:
                errors[CONF_DELAY_ON_SECONDS] = "invalid_delay"
            if delay_off is None:
                errors[CONF_DELAY_OFF_SECONDS] = "invalid_delay"
            if not errors:
                self._rule_data[CONF_SOURCE_ENTITY] = source
                self._rule_data[CONF_FOLLOW_INVERT] = bool(
                    user_input.get(CONF_FOLLOW_INVERT, False)
                )
                self._rule_data[CONF_DELAY_ON_SECONDS] = delay_on
                self._rule_data[CONF_DELAY_OFF_SECONDS] = delay_off
                self._rule_data[CONF_DELAY_SECONDS] = delay_on
                value_from = user_input.get(
                    CONF_SOURCE_VALUE_FROM, SOURCE_VALUE_FROM_STATE
                )
                self._rule_data[CONF_SOURCE_VALUE_FROM] = value_from
                if value_from == SOURCE_VALUE_FROM_ATTRIBUTE:
                    return await self.async_step_source_attribute_pick()
                self._rule_data[CONF_SOURCE_ATTRIBUTE] = None
                return await self.async_step_extras()

        return self.async_show_form(
            step_id="dynamic_state_params",
            data_schema=_dynamic_state_schema(
                exclude_targets=targets,
                source_default=self._rule_data.get(CONF_SOURCE_ENTITY),
                invert_default=bool(self._rule_data.get(CONF_FOLLOW_INVERT, False)),
                delay_on_default=self._rule_data.get(
                    CONF_DELAY_ON_SECONDS,
                    self._rule_data.get(CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS),
                ),
                delay_off_default=self._rule_data.get(
                    CONF_DELAY_OFF_SECONDS,
                    self._rule_data.get(CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS),
                ),
            ),
            errors=errors,
        )

    # ------------------------------------------------------------------ Dynamic attribute

    async def async_step_dynamic_attribute_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """dynamic_attribute first step: source + value-from + target attribute.
        Picking 'attribute' advances to the live attribute pick step."""
        errors: dict[str, str] = {}
        targets = self._rule_data.get(CONF_TARGET_ENTITIES, [])
        attr_options = _attributes_for_entities(targets, self.hass)

        if user_input is not None:
            source = user_input.get(CONF_SOURCE_ENTITY)
            target_attribute = user_input.get(CONF_ATTRIBUTE)
            delay = _coerce_delay(user_input.get(CONF_DELAY_SECONDS))
            errors = _validate_dynamic_attribute(source, targets, target_attribute)
            errors.update(
                _validate_value_from(self.hass, user_input, self._rule_data, source)
            )
            if delay is None:
                errors[CONF_DELAY_SECONDS] = "invalid_delay"
            if not errors:
                self._rule_data[CONF_SOURCE_ENTITY] = source
                self._rule_data[CONF_ATTRIBUTE] = target_attribute
                self._rule_data[CONF_DELAY_SECONDS] = delay
                value_from = user_input.get(
                    CONF_SOURCE_VALUE_FROM, SOURCE_VALUE_FROM_STATE
                )
                self._rule_data[CONF_SOURCE_VALUE_FROM] = value_from
                # Raw copy: no operator/threshold/target_value in dynamic_attribute.
                if value_from == SOURCE_VALUE_FROM_ATTRIBUTE:
                    return await self.async_step_source_attribute_pick()
                self._rule_data[CONF_SOURCE_ATTRIBUTE] = None
                return await self.async_step_extras()

        shown_attribute = (user_input or {}).get(CONF_ATTRIBUTE) or self._rule_data.get(
            CONF_ATTRIBUTE
        )
        return self.async_show_form(
            step_id="dynamic_attribute_params",
            description_placeholders={"attribute": str(shown_attribute or "")},
            data_schema=_dynamic_attribute_schema(
                attr_options,
                exclude_targets=targets,
                source_default=self._rule_data.get(CONF_SOURCE_ENTITY),
                target_attribute_default=self._rule_data.get(CONF_ATTRIBUTE),
                delay_default=self._rule_data.get(
                    CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS
                ),
            ),
            errors=errors,
        )

    # ------------------------------------------------ Source attribute pick (shared)

    async def async_step_source_attribute_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Second screen (both dynamic modes, value_from == attribute): pick one of
        the source entity's live attributes (beautified names)."""
        errors: dict[str, str] = {}
        source = self._rule_data.get(CONF_SOURCE_ENTITY)
        current = self._rule_data.get(CONF_SOURCE_ATTRIBUTE)
        options = _source_attribute_options(self.hass, source, current)

        if user_input is not None:
            source_attribute = (user_input.get(CONF_SOURCE_ATTRIBUTE) or "").strip()
            errors = _validate_source_attribute_pick(source_attribute)
            if not errors:
                self._rule_data[CONF_SOURCE_ATTRIBUTE] = source_attribute
                return await self.async_step_extras()

        return self.async_show_form(
            step_id="source_attribute_pick",
            data_schema=_source_attribute_pick_schema(options, current),
            errors=errors,
            description_placeholders={"source": _friendly_name(self.hass, source)},
        )

    # ------------------------------------------------------------------ Options toggles

    async def async_step_extras(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Opt-in toggles, sorted A-Z by visible label. The verify toggle is shown
        only for state modes (fixed_state / dynamic_state) — verify-after-enforce is
        state-only in v1, so it would be a dead toggle on an attribute rule."""
        verify_applicable = self._rule_data.get(CONF_MODE) in (
            MODE_FIXED_STATE,
            MODE_DYNAMIC_STATE,
        )
        if user_input is not None:
            self._add_debounce = bool(user_input.get(CONF_ADD_DEBOUNCE, False))
            self._custom_rate_limit = bool(
                user_input.get(CONF_CUSTOM_RATE_LIMIT, False)
            )
            # Only honor the verify toggle when it was actually shown; on an
            # attribute rule it is absent and verify stays off.
            self._rule_data[CONF_VERIFY_ENABLED] = verify_applicable and bool(
                user_input.get(CONF_VERIFY_ENABLED, False)
            )
            _LOGGER.debug(
                "Extras chosen: flags=%s debounce=%s custom_rate=%s verify=%s",
                user_input.get(CONF_ADD_FLAGS, False),
                self._add_debounce,
                self._custom_rate_limit,
                self._rule_data[CONF_VERIFY_ENABLED],
            )
            if user_input.get(CONF_ADD_FLAGS, False):
                return await self.async_step_flags()
            self._rule_data[CONF_FLAGS] = self._flags
            return await self._after_flags()

        # Order alphabetically by English label:
        # "Add extra conditions" → "Customize loop protection" → "Enable debounce"
        # → "Verify enforcement worked" (verify shown only for state modes).
        fields: dict[Any, Any] = {
            vol.Required(CONF_ADD_FLAGS, default=False): selector.BooleanSelector(),
            vol.Required(
                CONF_CUSTOM_RATE_LIMIT, default=False
            ): selector.BooleanSelector(),
            vol.Required(CONF_ADD_DEBOUNCE, default=False): selector.BooleanSelector(),
        }
        if verify_applicable:
            # New state-mode rules default verify ON (opt-out). The options flow and
            # storage fallback stay False so existing saved rules are untouched.
            fields[vol.Required(CONF_VERIFY_ENABLED, default=True)] = (
                selector.BooleanSelector()
            )
        return self.async_show_form(step_id="extras", data_schema=vol.Schema(fields))

    # ------------------------------------------------------------------ Flags (repeating)

    async def async_step_flags(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optional repeating step to collect flag conditions (AND'd)."""
        errors: dict[str, str] = {}
        last_entity: str | None = None

        if user_input is not None:
            entity = user_input.get(CONF_FLAG_ENTITY)
            match_state = str(user_input.get(CONF_FLAG_MATCH_STATE, "")).strip()
            add_another = user_input.get("add_another", False)
            last_entity = entity

            # Both fields must be set together; an empty pair just skips ahead.
            if entity and match_state and match_state.lower() in FORBIDDEN_STATES:
                # Never matchable: offline condition entities count as unmet (F-041).
                errors[CONF_FLAG_MATCH_STATE] = "forbidden_state"
            elif entity and match_state:
                self._flags.append(
                    {
                        CONF_FLAG_ENTITY: entity,
                        CONF_FLAG_MATCH_STATE: match_state,
                    }
                )
            elif entity or match_state:  # pragma: no branch
                errors["base"] = "incomplete_flag"

            if not errors and not add_another:
                self._rule_data[CONF_FLAGS] = self._flags
                return await self._after_flags()

        schema = vol.Schema(
            {
                vol.Optional(CONF_FLAG_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig()
                ),
                vol.Optional(CONF_FLAG_MATCH_STATE, default=""): str,
                vol.Optional("add_another", default=False): selector.BooleanSelector(),
            }
        )
        texts = await _flow_texts(self.hass)
        description_placeholders = {
            "count": str(len(self._flags)),
            "summary": ", ".join(
                f"{f[CONF_FLAG_ENTITY]}={f[CONF_FLAG_MATCH_STATE]}" for f in self._flags
            )
            or "—",
            "current_state": _current_state_hint(self.hass, last_entity, texts),
        }
        return self.async_show_form(
            step_id="flags",
            data_schema=schema,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def _after_flags(self) -> ConfigFlowResult:
        """Route after flags step: skip advanced entirely when no toggle was set."""
        if not self._add_debounce:
            self._rule_data[CONF_DEBOUNCE_ENABLED] = False
            self._rule_data[CONF_DEBOUNCE_SECONDS] = DEFAULT_DEBOUNCE_SECONDS
        if not self._custom_rate_limit:
            self._rule_data[CONF_MAX_ENFORCEMENTS_PER_MINUTE] = (
                DEFAULT_MAX_ENFORCEMENTS_PER_MINUTE
            )
        if self._add_debounce or self._custom_rate_limit:
            return await self.async_step_advanced()
        return await self._after_advanced()

    async def _after_advanced(self) -> ConfigFlowResult:
        """Common branch after advanced (or when advanced is skipped)."""
        if has_safety_target(self._rule_data[CONF_TARGET_ENTITIES]):
            return await self.async_step_safety()
        return await self.async_step_preview()

    # ------------------------------------------------------------------ Advanced

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Advanced step: shown only when debounce or custom rate-limit was opted into."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if self._add_debounce:
                self._rule_data[CONF_DEBOUNCE_ENABLED] = True
                self._rule_data[CONF_DEBOUNCE_SECONDS] = int(
                    user_input[CONF_DEBOUNCE_SECONDS]
                )
            if self._custom_rate_limit:
                if user_input.get(CONF_RATE_LIMIT_ENABLED, True):
                    raw = user_input.get(CONF_MAX_ENFORCEMENTS_PER_MINUTE)
                    try:
                        rate = int(float(raw))
                    except (
                        TypeError,
                        ValueError,
                    ):  # pragma: no cover — schema coerces to number
                        rate = -1
                    if (
                        rate < MIN_RATE_LIMIT or rate > MAX_RATE_LIMIT
                    ):  # pragma: no cover — selector clamps to MIN/MAX
                        errors[CONF_MAX_ENFORCEMENTS_PER_MINUTE] = "invalid_rate"
                    else:
                        self._rule_data[CONF_MAX_ENFORCEMENTS_PER_MINUTE] = rate
                else:
                    # Sentinel 0 disables loop protection for this rule.
                    self._rule_data[CONF_MAX_ENFORCEMENTS_PER_MINUTE] = 0
            if not errors:  # pragma: no branch
                return await self._after_advanced()

        fields: dict[Any, Any] = {}
        if self._add_debounce:
            fields[
                vol.Required(CONF_DEBOUNCE_SECONDS, default=DEFAULT_DEBOUNCE_SECONDS)
            ] = _debounce_selector()
        if self._custom_rate_limit:
            fields[vol.Required(CONF_RATE_LIMIT_ENABLED, default=True)] = (
                selector.BooleanSelector()
            )
            fields[
                vol.Optional(
                    CONF_MAX_ENFORCEMENTS_PER_MINUTE,
                    default=DEFAULT_MAX_ENFORCEMENTS_PER_MINUTE,
                )
            ] = _rate_selector()
        return self.async_show_form(
            step_id="advanced",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={
                "default_rate": str(DEFAULT_MAX_ENFORCEMENTS_PER_MINUTE)
            },
        )

    # ------------------------------------------------------------------ Safety ack

    async def async_step_safety(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Safety acknowledgment for cover/lock/climate targets."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input.get(CONF_SAFETY_ACKNOWLEDGED, False):
                errors[CONF_SAFETY_ACKNOWLEDGED] = "safety_not_acknowledged"
            else:
                self._rule_data[CONF_SAFETY_ACKNOWLEDGED] = True
                self._rule_data[CONF_SAFETY_ACKNOWLEDGED_DOMAINS] = sorted(
                    _safety_domains(self._rule_data[CONF_TARGET_ENTITIES])
                )
                return await self.async_step_preview()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SAFETY_ACKNOWLEDGED, default=False
                ): selector.BooleanSelector(),
            }
        )
        safety_targets = [
            e
            for e in self._rule_data.get(CONF_TARGET_ENTITIES, [])
            if e.split(".", 1)[0] in SAFETY_DOMAINS
        ]
        return self.async_show_form(
            step_id="safety",
            data_schema=schema,
            errors=errors,
            description_placeholders={"entities": ", ".join(safety_targets)},
        )

    # ------------------------------------------------------------------ Preview

    async def async_step_preview(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Final confirmation that creates the rule entry. Submit button = create."""
        if user_input is not None:
            _LOGGER.info(
                "Creating rule '%s' (id=%s, mode=%s, targets=%s)",
                self._rule_data.get(CONF_RULE_NAME),
                self._rule_data.get(CONF_RULE_ID),
                self._rule_data.get(CONF_MODE),
                self._rule_data.get(CONF_TARGET_ENTITIES),
            )
            _LOGGER.debug("Rule full payload: %s", self._rule_data)
            await self._async_ensure_hub()
            return self.async_create_entry(
                title=self._rule_data[CONF_RULE_NAME],
                data=self._rule_data,
            )

        return self.async_show_form(
            step_id="preview",
            data_schema=vol.Schema({}),
            description_placeholders={
                "summary": _build_summary(
                    self._rule_data, await _flow_texts(self.hass), self.hass
                )
            },
        )

    async def _async_ensure_hub(self) -> None:
        """Trigger hub creation if no hub entry exists yet."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
                _LOGGER.debug("Hub already exists; skipping ensure")
                return
        _LOGGER.info("Hub missing during rule create — triggering import flow")
        self.hass.async_create_task(
            self.hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_IMPORT},
                data={
                    "master_enabled": self.hass.data.get(DOMAIN, {}).get(
                        "hub_master_enabled", True
                    )
                },
            )
        )

    # ------------------------------------------------------------------ Options entry

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> EntityGuardOptionsFlow:
        """Return the options flow handler for a rule entry."""
        return EntityGuardOptionsFlow()


class EntityGuardOptionsFlow(OptionsFlow):
    """Options flow for editing an existing rule entry."""

    def __init__(self) -> None:
        """Initialize."""
        self._working: dict[str, Any] = {}
        self._opened: dict[str, Any] = {}

    # ------------------------------------------------------------------ Init / menu

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Top-level options menu — Hub entries are read-only."""
        if self.config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
            return self.async_abort(reason="hub_no_options")

        # Snapshot existing config once; each sub-step mutates ``_working`` and saves.
        # Seed from the merged {**data, **options} view — the same merge
        # parse_rule_config uses (models.py) — so the flow shows and edits exactly
        # what the engine runs: the values the number sliders and the debounce switch
        # persisted to entry.options, not the stale creation-time data values.
        if not self._working:  # pragma: no branch
            self._working = {
                **self.config_entry.data,
                **(self.config_entry.options or {}),
            }
            self._working.setdefault(CONF_FLAGS, [])
            self._opened = dict(self._working)

        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "edit_basics",
                "edit_mode",
                "edit_entities",
                "edit_flags",
                "edit_advanced",
            ],
            description_placeholders={
                "summary": _build_summary(
                    self._working, await _flow_texts(self.hass), self.hass
                )
            },
        )

    # ------------------------------------------------------------------ Persist helper

    def _save(self) -> ConfigFlowResult:
        """Persist edits to entry.options — the runtime source of truth.

        parse_rule_config merges {**data, **options} with options winning; the number
        sliders and the debounce switch also write to options, live, possibly while
        this flow is open. So only the keys this flow changed (vs the snapshot taken
        when it opened) are merged over the CURRENT {**data, **options}: a single
        owner (options), and any slider/switch value the user did not edit here
        keeps its live value (P-023).

        entry.data is left untouched, so structural keys (entry_type, rule_id) and
        the original name survive there for the readers that need them.

        entry.title must be updated explicitly: async_create_entry(title="") in an
        options flow sets entry.options to the returned data but does NOT touch
        entry.title. Without this call a rename would update the engine (which reads
        options) but leave the device name, entity friendly names, and repair-issue
        text stale until manually changed.

        Both title AND options are written in this single async_update_entry so the
        update listener fires at most once. The options-flow manager then calls
        async_update_entry(options=<same dict>) again as it finalizes the flow, but
        async_update_entry is a no-op (returns False, fires no listener) when the
        options are unchanged — so a rename reloads the entry exactly once, not twice.
        """
        # Only the keys this flow changed go over the LIVE options: a slider/switch
        # write made while the flow was open survives (P-023).
        changed = {
            k: v
            for k, v in self._working.items()
            if k not in self._opened or self._opened[k] != v
        }
        options = {
            **self.config_entry.data,
            **(self.config_entry.options or {}),
            **changed,
        }
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            title=options.get(CONF_RULE_NAME, self.config_entry.title),
            options=options,
        )
        return self.async_create_entry(title="", data=options)

    # ------------------------------------------------------------------ Basics

    async def async_step_edit_basics(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit name."""
        errors: dict[str, str] = {}

        if user_input is not None:
            name = str(user_input[CONF_RULE_NAME]).strip()
            if not name:
                errors[CONF_RULE_NAME] = "empty_rule_name"
            elif _rule_name_taken(
                self.hass.config_entries.async_entries(DOMAIN),
                name,
                ignore_entry_id=self.config_entry.entry_id,
            ):
                errors[CONF_RULE_NAME] = "name_already_exists"
            else:
                self._working[CONF_RULE_NAME] = name
                return self._save()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_RULE_NAME, default=self._working.get(CONF_RULE_NAME, "")
                ): str,
            }
        )
        return self.async_show_form(
            step_id="edit_basics", data_schema=schema, errors=errors
        )

    # ------------------------------------------------------------------ Entities

    async def async_step_edit_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit target entities (add/remove)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            entities = user_input.get(CONF_TARGET_ENTITIES, [])
            if not entities:
                errors[CONF_TARGET_ENTITIES] = "empty_target_entities"
            elif (
                err := _target_mode_error(self._working, entities, self.hass)
            ) and err != "stored_attribute_unsupported":
                errors[CONF_TARGET_ENTITIES] = err
            else:
                # Read before the targets change: legacy rules derive it from them.
                # Pruned to the new targets' safety domains: a removed domain is
                # re-asked if it is added back later (SAFE-1).
                acknowledged = _acknowledged_safety_domains(self._working)
                self._working[CONF_TARGET_ENTITIES] = entities
                self._working[CONF_SAFETY_ACKNOWLEDGED_DOMAINS] = sorted(
                    acknowledged & _safety_domains(entities)
                )
                return await self._after_targets_changed()

        follow = self._working.get(CONF_MODE) in (
            MODE_DYNAMIC_STATE,
            MODE_DYNAMIC_ATTRIBUTE,
        )
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_TARGET_ENTITIES,
                    default=self._working.get(CONF_TARGET_ENTITIES, []),
                ): _target_selector(
                    self._working.get(CONF_SOURCE_ENTITY) if follow else None
                ),
            }
        )
        return self.async_show_form(
            step_id="edit_entities",
            data_schema=schema,
            errors=errors,
        )

    async def _after_targets_changed(self) -> ConfigFlowResult:
        """Next step once edit_entities accepted a new target list: re-ask safety
        for a not-yet-acknowledged domain (SAFE-1), then — when the new targets
        don't support the stored attribute — the attribute choice offering THEIR
        attributes (F-015), else save."""
        targets = self._working[CONF_TARGET_ENTITIES]
        if _safety_domains(targets) - _acknowledged_safety_domains(self._working):
            return await self.async_step_edit_safety()
        if _target_mode_error(self._working, targets, self.hass):
            return await self.async_step_edit_mode()
        return self._save()

    async def async_step_edit_safety(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-acknowledge safety after adding a not-yet-acknowledged safety domain."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_SAFETY_ACKNOWLEDGED):
                errors[CONF_SAFETY_ACKNOWLEDGED] = "safety_not_acknowledged"
            else:
                self._working[CONF_SAFETY_ACKNOWLEDGED] = True
                self._working[CONF_SAFETY_ACKNOWLEDGED_DOMAINS] = sorted(
                    _acknowledged_safety_domains(self._working)
                    | _safety_domains(self._working[CONF_TARGET_ENTITIES])
                )
                return await self._after_targets_changed()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SAFETY_ACKNOWLEDGED, default=False
                ): selector.BooleanSelector()
            }
        )
        return self.async_show_form(
            step_id="edit_safety", data_schema=schema, errors=errors
        )

    # ------------------------------------------------------------------ Mode-specific

    async def async_step_edit_mode(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dispatch to the correct mode-specific edit step."""
        mode = self._working.get(CONF_MODE)
        if mode == MODE_FIXED_STATE:
            return await self.async_step_edit_state()
        if mode == MODE_DYNAMIC_STATE:
            return await self.async_step_edit_dynamic_state_params()
        if mode == MODE_DYNAMIC_ATTRIBUTE:
            return await self.async_step_edit_dynamic_attribute_params()
        return await self.async_step_edit_attribute()

    async def async_step_edit_state(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit state-mode parameters."""
        errors: dict[str, str] = {}

        if user_input is not None:
            triggers = [t.strip() for t in user_input.get(CONF_TRIGGER_STATES, [])]
            target = str(user_input.get(CONF_TARGET_STATE, "")).strip()
            delay = _coerce_delay(user_input.get(CONF_DELAY_SECONDS))
            if not triggers:
                errors[CONF_TRIGGER_STATES] = "empty_trigger_states"
            elif any(t.lower() in FORBIDDEN_STATES for t in triggers):
                errors[CONF_TRIGGER_STATES] = "forbidden_state"
            elif not target:
                errors[CONF_TARGET_STATE] = "empty_target_state"
            elif target.lower() in FORBIDDEN_STATES:
                errors[CONF_TARGET_STATE] = "forbidden_state"
            elif target.lower() in [t.lower() for t in triggers]:
                errors[CONF_TARGET_STATE] = "target_in_triggers"
            elif delay is None:
                errors[CONF_DELAY_SECONDS] = "invalid_delay"
            else:
                self._working[CONF_TRIGGER_STATES] = triggers
                self._working[CONF_TARGET_STATE] = target
                self._working[CONF_DELAY_SECONDS] = delay
                return self._save()

        targets = self._working.get(CONF_TARGET_ENTITIES, [])
        state_options = _states_for_entities(targets)
        target_options = _states_for_entities(targets, self.hass)
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_TRIGGER_STATES,
                    default=self._working.get(
                        CONF_TRIGGER_STATES, DEFAULT_TRIGGER_STATES
                    ),
                ): _trigger_states_selector(state_options),
                vol.Required(
                    CONF_TARGET_STATE,
                    default=self._working.get(
                        CONF_TARGET_STATE, _default_target_state(target_options)
                    ),
                ): _target_state_selector(target_options),
                vol.Required(
                    CONF_DELAY_SECONDS,
                    default=self._working.get(
                        CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS
                    ),
                ): _delay_selector(),
            }
        )
        return self.async_show_form(
            step_id="edit_state", data_schema=schema, errors=errors
        )

    async def async_step_edit_dynamic_state_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit dynamic_state first step: source + invert + value-from."""
        errors: dict[str, str] = {}
        targets = self._working.get(CONF_TARGET_ENTITIES, [])

        if user_input is not None:
            source = user_input.get(CONF_SOURCE_ENTITY)
            delay_on = _coerce_delay(user_input.get(CONF_DELAY_ON_SECONDS))
            delay_off = _coerce_delay(user_input.get(CONF_DELAY_OFF_SECONDS))
            errors = _validate_dynamic_state(source, targets)
            errors.update(
                _validate_value_from(self.hass, user_input, self._working, source)
            )
            if delay_on is None:
                errors[CONF_DELAY_ON_SECONDS] = "invalid_delay"
            if delay_off is None:
                errors[CONF_DELAY_OFF_SECONDS] = "invalid_delay"
            if not errors:
                self._working[CONF_SOURCE_ATTRIBUTE] = _kept_source_attribute(
                    self._working, source
                )
                self._working[CONF_SOURCE_ENTITY] = source
                self._working[CONF_FOLLOW_INVERT] = bool(
                    user_input.get(CONF_FOLLOW_INVERT, False)
                )
                self._working[CONF_DELAY_ON_SECONDS] = delay_on
                self._working[CONF_DELAY_OFF_SECONDS] = delay_off
                self._working[CONF_DELAY_SECONDS] = delay_on
                value_from = user_input.get(
                    CONF_SOURCE_VALUE_FROM, SOURCE_VALUE_FROM_STATE
                )
                self._working[CONF_SOURCE_VALUE_FROM] = value_from
                if value_from == SOURCE_VALUE_FROM_ATTRIBUTE:
                    return await self.async_step_edit_source_attribute_pick()
                self._working[CONF_SOURCE_ATTRIBUTE] = None
                return self._save()

        return self.async_show_form(
            step_id="edit_dynamic_state_params",
            data_schema=_dynamic_state_schema(
                exclude_targets=targets,
                source_default=self._working.get(CONF_SOURCE_ENTITY),
                invert_default=bool(self._working.get(CONF_FOLLOW_INVERT, False)),
                delay_on_default=self._working.get(
                    CONF_DELAY_ON_SECONDS,
                    self._working.get(CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS),
                ),
                delay_off_default=self._working.get(
                    CONF_DELAY_OFF_SECONDS,
                    self._working.get(CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS),
                ),
                value_from_default=self._working.get(
                    CONF_SOURCE_VALUE_FROM, SOURCE_VALUE_FROM_STATE
                ),
            ),
            errors=errors,
        )

    async def async_step_edit_dynamic_attribute_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit dynamic_attribute first step: source + value-from + target attr."""
        errors: dict[str, str] = {}
        targets = self._working.get(CONF_TARGET_ENTITIES, [])
        attr_options = _attributes_for_entities(
            targets, self.hass, self._working.get(CONF_ATTRIBUTE)
        )
        if not attr_options:
            # Legacy rule saved before F-014 (e.g. switch + brightness): same
            # explanation as edit_attribute instead of an empty, unsubmittable list.
            return self.async_show_form(
                step_id="edit_dynamic_attribute_params",
                data_schema=vol.Schema({}),
                errors={"base": "attribute_invalid_for_target"},
            )

        if user_input is not None:
            source = user_input.get(CONF_SOURCE_ENTITY)
            target_attribute = user_input.get(CONF_ATTRIBUTE)
            delay = _coerce_delay(user_input.get(CONF_DELAY_SECONDS))
            errors = _validate_dynamic_attribute(source, targets, target_attribute)
            errors.update(
                _validate_value_from(self.hass, user_input, self._working, source)
            )
            if delay is None:
                errors[CONF_DELAY_SECONDS] = "invalid_delay"
            if not errors:
                self._working[CONF_SOURCE_ATTRIBUTE] = _kept_source_attribute(
                    self._working, source
                )
                self._working[CONF_SOURCE_ENTITY] = source
                self._working[CONF_ATTRIBUTE] = target_attribute
                self._working[CONF_DELAY_SECONDS] = delay
                value_from = user_input.get(
                    CONF_SOURCE_VALUE_FROM, SOURCE_VALUE_FROM_STATE
                )
                self._working[CONF_SOURCE_VALUE_FROM] = value_from
                if value_from == SOURCE_VALUE_FROM_ATTRIBUTE:
                    return await self.async_step_edit_source_attribute_pick()
                self._working[CONF_SOURCE_ATTRIBUTE] = None
                return self._save()

        stored = self._working.get(CONF_ATTRIBUTE)
        if user_input is None and stored and stored not in attr_options:
            # Redirected from edit_entities (F-015): say why the pick changed.
            errors = {"base": "stored_attribute_unsupported"}
        return self.async_show_form(
            step_id="edit_dynamic_attribute_params",
            description_placeholders={"attribute": str(stored or "")},
            data_schema=_dynamic_attribute_schema(
                attr_options,
                exclude_targets=targets,
                source_default=self._working.get(CONF_SOURCE_ENTITY),
                target_attribute_default=self._working.get(CONF_ATTRIBUTE),
                delay_default=self._working.get(
                    CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS
                ),
                value_from_default=self._working.get(
                    CONF_SOURCE_VALUE_FROM, SOURCE_VALUE_FROM_STATE
                ),
            ),
            errors=errors,
        )

    async def async_step_edit_source_attribute_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit second screen (both dynamic modes, value_from == attribute): pick
        one of the source's live attributes (beautified names)."""
        errors: dict[str, str] = {}
        source = self._working.get(CONF_SOURCE_ENTITY)
        current = self._working.get(CONF_SOURCE_ATTRIBUTE)
        options = _source_attribute_options(self.hass, source, current)

        if user_input is not None:
            source_attribute = (user_input.get(CONF_SOURCE_ATTRIBUTE) or "").strip()
            errors = _validate_source_attribute_pick(source_attribute)
            if not errors:
                self._working[CONF_SOURCE_ATTRIBUTE] = source_attribute
                return self._save()

        return self.async_show_form(
            step_id="edit_source_attribute_pick",
            data_schema=_source_attribute_pick_schema(options, current),
            errors=errors,
            description_placeholders={"source": _friendly_name(self.hass, source)},
        )

    async def async_step_edit_attribute(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit attribute mode: choose which attribute to enforce."""

        attr_options = _attributes_for_entities(
            self._working.get(CONF_TARGET_ENTITIES, []),
            self.hass,
            self._working.get(CONF_ATTRIBUTE),
        )
        if not attr_options:
            # Legacy rule saved before F-014 (e.g. switch + brightness): nothing
            # settable to offer — explain instead of re-offering the stale pick.
            return self.async_show_form(
                step_id="edit_attribute",
                data_schema=vol.Schema({}),
                errors={"base": "attribute_invalid_for_target"},
            )
        if user_input is not None:
            self._working[CONF_ATTRIBUTE] = user_input[CONF_ATTRIBUTE]
            return await self.async_step_edit_attribute_params()

        # A stored attribute the targets no longer support is NOT re-offered; the
        # form says why (also the F-015 redirect from edit_entities).
        stored = self._working.get(CONF_ATTRIBUTE)
        errors: dict[str, str] = {}
        current_attr = stored
        if current_attr not in attr_options:
            current_attr = attr_options[0]
            if stored:
                errors["base"] = "stored_attribute_unsupported"
        return self.async_show_form(
            step_id="edit_attribute",
            data_schema=_attribute_choice_schema(
                attr_options,
                current_attr,
            ),
            errors=errors,
            description_placeholders={"attribute": str(stored or "")},
        )

    async def async_step_edit_attribute_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit attribute mode: parameters for the chosen attribute."""
        errors: dict[str, str] = {}
        selected_attr = self._working[CONF_ATTRIBUTE]  # set by edit_attribute

        if user_input is not None:
            delay = _coerce_delay(user_input.get(CONF_DELAY_SECONDS))
            if delay is None:
                errors[CONF_DELAY_SECONDS] = "invalid_delay"
            elif selected_attr == ATTR_RGB_COLOR:
                target_value = _coerce_rgb_color(user_input.get(CONF_TARGET_VALUE))
                if target_value is None:
                    errors[CONF_TARGET_VALUE] = "invalid_rgb_color"
                else:
                    self._working[CONF_OPERATOR] = None
                    self._working[CONF_THRESHOLD] = None
                    self._working[CONF_TARGET_VALUE] = target_value
                    self._working[CONF_DELAY_SECONDS] = delay
                    return self._save()
            elif selected_attr == ATTR_COLOR_TEMP_KELVIN:
                target_value = _coerce_color_temp_kelvin(
                    user_input.get(CONF_TARGET_VALUE)
                )
                if target_value is None:
                    errors[CONF_TARGET_VALUE] = "invalid_color_temp_kelvin"
                else:
                    self._working[CONF_OPERATOR] = None
                    self._working[CONF_THRESHOLD] = None
                    self._working[CONF_TARGET_VALUE] = target_value
                    self._working[CONF_DELAY_SECONDS] = delay
                    return self._save()
            else:
                try:
                    threshold = float(user_input[CONF_THRESHOLD])
                    target_value = float(user_input[CONF_TARGET_VALUE])
                except (
                    TypeError,
                    ValueError,
                ):  # pragma: no cover — vol.Coerce(float) in schema prevents this
                    errors["base"] = "invalid_threshold"
                else:
                    self._working[CONF_OPERATOR] = user_input[CONF_OPERATOR]
                    self._working[CONF_THRESHOLD] = threshold
                    self._working[CONF_TARGET_VALUE] = target_value
                    self._working[CONF_DELAY_SECONDS] = delay
                    return self._save()

        return self.async_show_form(
            step_id="edit_attribute_params",
            data_schema=_attribute_schema(
                selected_attr,
                target_value_default=self._working.get(CONF_TARGET_VALUE),
                threshold_default=self._working.get(CONF_THRESHOLD, 0),
                operator_default=self._working.get(
                    CONF_OPERATOR, SUPPORTED_OPERATORS[0]
                ),
                delay_default=self._working.get(
                    CONF_DELAY_SECONDS, DEFAULT_DELAY_SECONDS
                ),
            ),
            errors=errors,
        )

    # ------------------------------------------------------------------ Flags

    async def async_step_edit_flags(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit flag list — pass JSON-friendly compact representation."""
        errors: dict[str, str] = {}
        last_entity: str | None = None

        if user_input is not None:
            action = user_input.get("action", "save")
            entity = user_input.get(CONF_FLAG_ENTITY)
            match_state = str(user_input.get(CONF_FLAG_MATCH_STATE, "")).strip()
            last_entity = entity

            match action:
                case "clear":
                    _LOGGER.debug("Flag action: clear all conditions")
                    self._working[CONF_FLAGS] = []
                    return self._save()

                case "replace":
                    if not entity or not match_state:
                        errors["base"] = "incomplete_flag"
                    elif match_state.lower() in FORBIDDEN_STATES:
                        errors[CONF_FLAG_MATCH_STATE] = "forbidden_state"
                    else:
                        _LOGGER.debug(
                            "Flag action: replace with single condition %s=%s",
                            entity,
                            match_state,
                        )
                        self._working[CONF_FLAGS] = [
                            {
                                CONF_FLAG_ENTITY: entity,
                                CONF_FLAG_MATCH_STATE: match_state,
                            }
                        ]
                        return self._save()

                case "add":
                    if not entity or not match_state:
                        errors["base"] = "incomplete_flag"
                    elif match_state.lower() in FORBIDDEN_STATES:
                        errors[CONF_FLAG_MATCH_STATE] = "forbidden_state"
                    else:
                        existing = list(self._working.get(CONF_FLAGS, []))
                        existing.append(
                            {
                                CONF_FLAG_ENTITY: entity,
                                CONF_FLAG_MATCH_STATE: match_state,
                            }
                        )
                        _LOGGER.debug(
                            "Flag action: add condition %s=%s (total: %d)",
                            entity,
                            match_state,
                            len(existing),
                        )
                        self._working[CONF_FLAGS] = existing
                        return self._save()

                case _:
                    _LOGGER.debug("Flag action: save without changes")
                    return self._save()

        flags = self._working.get(CONF_FLAGS, [])
        summary = (
            ", ".join(
                f"{f[CONF_FLAG_ENTITY]}={f[CONF_FLAG_MATCH_STATE]}" for f in flags
            )
            or "—"
        )

        schema = vol.Schema(
            {
                vol.Optional(CONF_FLAG_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig()
                ),
                vol.Optional(CONF_FLAG_MATCH_STATE, default=""): str,
                vol.Required("action", default="save"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["save", "add", "replace", "clear"],
                        translation_key="flag_action",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="edit_flags",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "summary": summary,
                "current_state": _current_state_hint(
                    self.hass, last_entity, await _flow_texts(self.hass)
                ),
            },
        )

    # ------------------------------------------------------------------ Advanced

    async def async_step_edit_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit debounce + rate limit (+ verify for state modes)."""
        verify_applicable = self._working.get(CONF_MODE) in (
            MODE_FIXED_STATE,
            MODE_DYNAMIC_STATE,
        )
        if user_input is not None:
            self._working[CONF_DEBOUNCE_ENABLED] = bool(
                user_input[CONF_DEBOUNCE_ENABLED]
            )
            self._working[CONF_DEBOUNCE_SECONDS] = int(
                user_input[CONF_DEBOUNCE_SECONDS]
            )
            # 0 disables loop protection (the engine and parse_rule_config honor it,
            # and the slider can reach 0). The numeric field's own min is
            # MIN_RATE_LIMIT (1), so a dedicated toggle expresses the disabled state —
            # mirroring the create flow — instead of clamping 0 back up to 1.
            if user_input.get(CONF_RATE_LIMIT_ENABLED, True):
                self._working[CONF_MAX_ENFORCEMENTS_PER_MINUTE] = int(
                    user_input[CONF_MAX_ENFORCEMENTS_PER_MINUTE]
                )
            else:
                self._working[CONF_MAX_ENFORCEMENTS_PER_MINUTE] = 0
            # Verify toggle only when shown (state modes); untouched on attribute rules.
            if verify_applicable:
                self._working[CONF_VERIFY_ENABLED] = bool(
                    user_input.get(CONF_VERIFY_ENABLED, False)
                )
            return self._save()

        current_rate = self._working.get(
            CONF_MAX_ENFORCEMENTS_PER_MINUTE, DEFAULT_MAX_ENFORCEMENTS_PER_MINUTE
        )
        fields: dict[Any, Any] = {
            vol.Required(
                CONF_DEBOUNCE_ENABLED,
                default=self._working.get(
                    CONF_DEBOUNCE_ENABLED, DEFAULT_DEBOUNCE_ENABLED
                ),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_DEBOUNCE_SECONDS,
                default=self._working.get(
                    CONF_DEBOUNCE_SECONDS, DEFAULT_DEBOUNCE_SECONDS
                ),
            ): _debounce_selector(),
            vol.Required(
                CONF_RATE_LIMIT_ENABLED,
                default=current_rate not in (None, 0),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_MAX_ENFORCEMENTS_PER_MINUTE,
                # Never seed below the selector min; 0 (disabled) is carried by
                # the toggle above, so show the default rate when disabled.
                default=current_rate
                if current_rate
                else DEFAULT_MAX_ENFORCEMENTS_PER_MINUTE,
            ): _rate_selector(),
        }
        if verify_applicable:
            fields[
                vol.Required(
                    CONF_VERIFY_ENABLED,
                    default=self._working.get(CONF_VERIFY_ENABLED, False),
                )
            ] = selector.BooleanSelector()
        return self.async_show_form(
            step_id="edit_advanced", data_schema=vol.Schema(fields)
        )
