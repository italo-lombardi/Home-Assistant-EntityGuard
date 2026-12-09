"""Guards against two mechanical i18n bugs a human review misses:

1. A locale file pasted wholesale from English (forgot to translate it).
2. A key present in en.json but missing from a locale (silent English
   fallback at runtime).

Neither catches *wrong wording* — that needs a native-speaker review. These
only catch "nobody translated this at all".
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

TRANSLATIONS = (
    Path(__file__).parent.parent / "custom_components" / "entity_guard" / "translations"
)

# A genuine translation matches English only on a handful of cognates/brand
# words. Measured max across all 28 locales is 1.7% (5/290); a wholesale
# English paste is 100%. 15% sits ~9x above the noise floor and far below any
# paste, so it flags a pasted file without tripping on real cognates.
_MAX_ENGLISH_RATIO = 0.15


def _flatten(obj: object, prefix: str = "") -> dict[str, str]:
    """Return {dotted.key.path: value} for every leaf string in a nested dict."""
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else k))
    elif isinstance(obj, str):
        out[prefix] = obj
    else:
        # HA translation files are dict-of-strings; a list/number/bool leaf
        # would silently vanish from the map and escape both tests below.
        # Fail loudly instead so a future non-string value gets coverage.
        raise TypeError(f"unexpected leaf at {prefix!r}: {type(obj).__name__}")
    return out


def _load(name: str) -> dict[str, str]:
    return _flatten(json.loads((TRANSLATIONS / name).read_text(encoding="utf-8")))


def _locale_files() -> list[str]:
    return sorted(p.name for p in TRANSLATIONS.glob("*.json") if p.name != "en.json")


@pytest.fixture(scope="module")
def english() -> dict[str, str]:
    return _load("en.json")


@pytest.mark.parametrize("name", _locale_files())
def test_locale_is_not_english_paste(name: str, english: dict[str, str]) -> None:
    """A locale whose values are mostly identical to English was never
    translated (e.g. an English file copied under a locale name)."""
    locale = _load(name)
    shared = [k for k in locale if k in english]
    assert shared, f"{name}: no keys overlap en.json — structure drift"
    identical = sum(locale[k] == english[k] for k in shared)
    ratio = identical / len(shared)
    assert ratio < _MAX_ENGLISH_RATIO, (
        f"{name}: {ratio:.0%} of strings identical to English "
        f"({identical}/{len(shared)}) — looks pasted, not translated"
    )


@pytest.mark.parametrize("name", _locale_files())
def test_locale_has_every_english_key(name: str, english: dict[str, str]) -> None:
    """A key missing from a locale silently falls back to English at runtime."""
    missing = sorted(set(english) - set(_load(name)))
    assert not missing, f"{name} missing keys (would fall back to English): {missing}"


STRINGS = TRANSLATIONS.parent / "strings.json"
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

_SUPPRESSED_KEYS = (
    "device_automation.trigger_type.suppressed",
    "triggers.suppressed.name",
    "triggers.suppressed.description",
)
_DEBOUNCE_HELP_KEYS = (
    "config.step.extras.data_description.add_debounce",
    "options.step.edit_advanced.data_description.debounce_enabled",
)


def test_strings_json_matches_en_json() -> None:
    """strings.json is the source; en.json must carry the identical text."""
    strings = _flatten(json.loads(STRINGS.read_text(encoding="utf-8")))
    assert strings == _load("en.json")


@pytest.mark.parametrize("name", _locale_files())
def test_locale_key_and_placeholder_parity(name: str, english: dict[str, str]) -> None:
    """No extra keys, and every string keeps exactly en's {placeholders}."""
    locale = _load(name)
    assert set(locale) == set(english), sorted(set(locale) ^ set(english))
    bad = {
        k: (
            sorted(set(_PLACEHOLDER.findall(english[k]))),
            sorted(set(_PLACEHOLDER.findall(v))),
        )
        for k, v in locale.items()
        if set(_PLACEHOLDER.findall(v)) != set(_PLACEHOLDER.findall(english[k]))
    }
    assert not bad, f"{name} placeholder drift: {bad}"


@pytest.mark.parametrize("key", _SUPPRESSED_KEYS)
def test_suppressed_trigger_is_labelled_manual(
    english: dict[str, str], key: str
) -> None:
    """EVENT_SUPPRESSED fires only from async_suppress (suppress service, the
    card's Suppress button, panic_stop). Loop protection fires loop_detected,
    so the suppressed trigger must not claim it (F-007)."""
    text = english[key]
    assert "loop protection" not in text.lower()
    assert "manual" in text.lower()
    assert "panic stop" in text.lower()


def test_suppressed_trigger_points_to_loop_detected(english: dict[str, str]) -> None:
    assert "loop_detected" in english["triggers.suppressed.description"]


@pytest.mark.parametrize("key", _DEBOUNCE_HELP_KEYS)
def test_debounce_help_describes_post_enforce_cooldown(
    english: dict[str, str], key: str
) -> None:
    """Debounce is a post-enforce lockout with one re-check at expiry, not a
    settle window (F-023 / F-010)."""
    text = english[key].lower()
    assert "stays the same" not in text
    assert "back-and-forth" not in text
    assert "cooldown after each enforcement" in text
    assert "when the window ends" in text
    assert "delay" in text


@pytest.mark.parametrize("name", _locale_files())
def test_locale_suppressed_trigger_points_to_loop_detected(name: str) -> None:
    """Every locale carries the F-007 re-translation (keeps the literal id)."""
    assert "loop_detected" in _load(name)["triggers.suppressed.description"]


# Base-commit (938548b) text of every string this fix rewrote, per file. A
# snapshot instead of `git show` so the guard also runs on CI's shallow clone.
_STALE = json.loads(
    (Path(__file__).parent / "fixtures" / "i18n_stale_938548b.json").read_text(
        encoding="utf-8"
    )
)
_ATTR_INVALID_KEYS = (
    "config.error.attribute_invalid_for_target",
    "options.error.attribute_invalid_for_target",
)
_SOURCE_IN_TARGETS_KEYS = (
    "config.error.source_in_targets",
    "options.error.source_in_targets",
)
_ENTITY_MISSING_KEYS = (
    "issues.target_entity_missing.title",
    "issues.target_entity_missing.description",
)
_FORBIDDEN_STATE_KEYS = (
    "config.error.forbidden_state",
    "options.error.forbidden_state",
)
_G303_F066_KEYS = (
    "services.list_rules.description",
    "exceptions.rule_name_ambiguous.message",
)


def _load_any(name: str) -> dict[str, str]:
    if name == "strings.json":
        return _flatten(json.loads(STRINGS.read_text(encoding="utf-8")))
    return _load(name)


def test_stale_snapshot_covers_every_file() -> None:
    assert set(_STALE) == {"strings.json", "en.json", *_locale_files()}
    keys = {
        *_SUPPRESSED_KEYS,
        *_DEBOUNCE_HELP_KEYS,
        *_ATTR_INVALID_KEYS,
        *_SOURCE_IN_TARGETS_KEYS,
        *_ENTITY_MISSING_KEYS,
        *_FORBIDDEN_STATE_KEYS,
        *_G303_F066_KEYS,
    }
    assert all(set(v) == keys for v in _STALE.values())


@pytest.mark.parametrize("name", sorted(_STALE))
def test_changed_strings_were_rewritten(name: str) -> None:
    """Every file (en, strings.json, 28 locales) carries the new text for all
    rewritten keys, not the base-commit wording (F-007 / F-023 / F-014 /
    source_in_targets / G-205 / forbidden_state / G-303 / F-066)."""
    current = _load_any(name)
    stale = [k for k, old in _STALE[name].items() if current[k] == old]
    assert not stale, f"{name} still has base-commit text for: {stale}"


@pytest.mark.parametrize("name", ["en.json", *_locale_files()])
def test_debounce_help_names_delay_generically(name: str) -> None:
    """Help must not quote a fixed-mode 'Delay (seconds)' field label (any
    config or options step): dynamic_state rules have 'Delay when turning
    on/off' fields instead."""
    locale = _load(name)
    labels = {v for k, v in locale.items() if k.endswith(".data.delay_seconds")}
    assert len(labels) >= 1
    quoted = [
        (label, k)
        for label in labels
        for k in _DEBOUNCE_HELP_KEYS
        if label in locale[k]
    ]
    assert not quoted, f"{name} quotes field label(s) in {quoted}"


@pytest.mark.parametrize("name", sorted(_STALE))
def test_attribute_invalid_same_in_config_and_options(name: str) -> None:
    locale = _load_any(name)
    assert locale[_ATTR_INVALID_KEYS[0]] == locale[_ATTR_INVALID_KEYS[1]]


@pytest.mark.parametrize("key", _ATTR_INVALID_KEYS)
def test_attribute_invalid_points_to_state_rule(
    english: dict[str, str], key: str
) -> None:
    """F-014: raised when no target supports any settable attribute."""
    assert english[key] == (
        "None of the selected targets supports an attribute Entity Guard can "
        "set. Use a state rule instead."
    )


@pytest.mark.parametrize("name", sorted(_STALE))
def test_source_in_targets_same_in_config_and_options(name: str) -> None:
    locale = _load_any(name)
    assert locale[_SOURCE_IN_TARGETS_KEYS[0]] == locale[_SOURCE_IN_TARGETS_KEYS[1]]


@pytest.mark.parametrize("key", _SOURCE_IN_TARGETS_KEYS)
def test_source_in_targets_fits_source_and_targets_field(
    english: dict[str, str], key: str
) -> None:
    """Shown on the source field (create/edit mode) AND on the targets field
    (edit_entities), so it must not tell the user to change the source."""
    assert english[key] == "The source entity cannot also be a target."


def test_entity_missing_issue_covers_any_rule_entity(english: dict[str, str]) -> None:
    """G-205: the repair also lists a dynamic rule's missing source entity, so
    the text must not say every listed entity is a target."""
    title = english["issues.target_entity_missing.title"]
    desc = english["issues.target_entity_missing.description"]
    assert title == 'Entity missing in rule "{rule_name}"'
    assert "target entity/entities" not in desc
    assert desc.startswith(
        "The following entity/entities used by this rule no longer exist: "
        "{missing_entities}."
    )


_DEAD_KEYS = (
    "config.abort.name_already_exists",
    "options.abort.name_already_exists",
    "options.error.invalid_rate",
)


@pytest.mark.parametrize("name", sorted(_STALE))
def test_dead_flow_keys_removed(name: str) -> None:
    """F-056: name_already_exists is only ever a form error, and the options
    flow never sets invalid_rate, so these keys are never shown."""
    present = [k for k in _DEAD_KEYS if k in _load_any(name)]
    assert not present, f"{name} still carries never-emitted keys: {present}"


@pytest.mark.parametrize("name", sorted(_STALE))
def test_status_labels_not_under_dead_selector(name: str) -> None:
    """F-029: no selector uses translation_key='status'; the labels belong under
    entity.sensor.status.state."""
    assert not [k for k in _load_any(name) if k.startswith("selector.status.")]


@pytest.mark.parametrize("name", sorted(_STALE))
def test_forbidden_state_same_in_config_and_options(name: str) -> None:
    locale = _load_any(name)
    assert locale[_FORBIDDEN_STATE_KEYS[0]] == locale[_FORBIDDEN_STATE_KEYS[1]]


@pytest.mark.parametrize("key", _FORBIDDEN_STATE_KEYS)
def test_forbidden_state_mentions_conditions(english: dict[str, str], key: str) -> None:
    """forbidden_state is also raised on a condition's required state (F-041),
    so the text must not say it only applies to triggers and targets."""
    assert english[key] == (
        "States 'unavailable', 'unknown', and 'none' cannot be used as triggers, "
        "targets, or condition states."
    )


# Per-locale wording that contradicts the file's own canonical term, checked
# across every value of the locale (regex, case-sensitive):
# - fr/it name the suppress action "Supprimer"/"Sopprimi" everywhere else
#   (service name, status label, suppressed_until, clear_suppression).
# - fi names the loop "valvontasilmukka" in the loop_detected label the
#   suppressed description quotes.
# - it/nl call the cooldown "cooldown" (status, remaining, ends, reset button).
# - pl calls the cooldown "czas odnowienia"; a bare "odnowienie" means renewal.
# - es addresses the user as "usted" (Elija, Marque, Deje); no tu imperatives.
# - ru names an entity "сущность"; tr names enforcing "uygulamak".
_OFF_VOCAB = {
    "fr.json": (r"(?i)suspen",),
    "it.json": (r"(?i)sospe", r"(?i)\bin pausa\b"),
    "fi.json": (r"(?i)pakotussilmuk",),
    "nl.json": (r"(?i)afkoel",),
    "pl.json": (r"(?i)(?<!czas )(?<!czasie )(?<!czasu )(?<!czasy )odnowie",),
    "es.json": (
        r"\b(Elige|Marca esta|Configura|Actualiza|Haz)\b",
        r"\busa en su lugar\b",
        r"\bElimínala y vuelve\b",
        r"(?i)\bdestino",  # target is "objetivo" everywhere else
        r"(?i)suspend",  # suppress is "suprimir"/"suprimida" everywhere else
        r"anadir",  # accent: "añadir"
    ),
    "ru.json": (r"(?i)объект",),
    "tr.json": (
        r"(?i)zorunlu tut",
        r"(?i)ask.ya",
    ),  # "askiya alinir"; suppress is "bastirmak"
    "hu.json": (r"(?i)felfüggeszt",),  # suppress is "elnyom"
    "el.json": (r"(?i)αναστέλλ|ανεστάλ",),  # suppress is "καταστέλλ" / "κατεστάλη"
}


@pytest.mark.parametrize("name", sorted(_OFF_VOCAB))
def test_locale_uses_its_own_canonical_terms(name: str) -> None:
    hits = [
        (k, pattern)
        for k, value in _load(name).items()
        for pattern in _OFF_VOCAB[name]
        if re.search(pattern, value)
    ]
    assert not hits, f"{name} off-vocabulary terms: {hits}"


def test_lt_cancelled_texts_use_canonical_terms() -> None:
    """lt says "nuslopinta" for suppressed ("sustabdyta" drifted in) and "šaltinio
    esybė" for the follow source (not "sekamas šaltinis"). Key-scoped: lt
    legitimately uses "sustabdyti" (stopped) in the rate-limit help."""
    lt = _load("lt.json")
    description = lt["triggers.cancelled.description"]
    assert "nuslopinta" in description
    assert "sustabdyta" not in description
    for key in (
        "triggers.cancelled.name",
        "triggers.cancelled.description",
        "device_automation.trigger_type.cancelled",
    ):
        assert "šaltinio esybė" in lt[key], key
        assert "sekamas" not in lt[key], key


# "Offline" (the target / follow source is unavailable) and "unreachable" (a target
# never reached its state after retries) are different signals. A cancelled text
# that reused the locale's unreachable word read as the wrong event.
_UNREACHABLE_KEYS = (
    "entity.binary_sensor.recently_enforced_unreachable.name",
    "triggers.unreachable.name",
    "device_automation.trigger_type.unreachable",
)
_OFFLINE_KEYS = (
    "triggers.cancelled.name",
    "triggers.cancelled.description",
    "device_automation.trigger_type.cancelled",
)
# Vocabulary every trigger text shares (rule, target, "Entity Guard", ...).
_NEUTRAL_KEYS = (
    "triggers.enforced.name",
    "triggers.skipped.name",
    "triggers.loop_detected.name",
    "triggers.suppressed.name",
    "triggers.verified.name",
    "device_automation.trigger_type.enforced",
    "device_automation.trigger_type.skipped",
    "device_automation.trigger_type.loop_detected",
    "device_automation.trigger_type.verified",
    "device_automation.trigger_type.suppressed",
)


def _stems(texts: list[str]) -> set[str]:
    return {
        word[:6]
        for text in texts
        for word in re.findall(r"[^\W\d_]+", text.casefold())
        if len(word) >= 6
    }


@pytest.mark.parametrize("name", _locale_files())
def test_offline_wording_shares_no_stem_with_unreachable(name: str) -> None:
    locale = _load(name)
    shared = (
        _stems([locale[k] for k in _OFFLINE_KEYS])
        & _stems([locale[k] for k in _UNREACHABLE_KEYS])
    ) - _stems([locale[k] for k in _NEUTRAL_KEYS])
    assert not shared, f"{name}: offline text reuses an unreachable word: {shared}"
