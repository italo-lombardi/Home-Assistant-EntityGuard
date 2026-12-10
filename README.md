# Entity Guard for Home Assistant

<a href="https://github.com/italo-lombardi/Home-Assistant-EntityGuard/releases"><img src="https://img.shields.io/github/v/release/italo-lombardi/Home-Assistant-EntityGuard" alt="GitHub Release"></a>
<a href="https://www.home-assistant.io/integrations/#marketplace"><img src="https://img.shields.io/badge/Marketplace-Integration-41BDF5.svg" alt="Home Assistant Marketplace"></a>
<a href="https://github.com/italo-lombardi/Home-Assistant-EntityGuard"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.entity_guard.total&label=installs&color=41BDF5" alt="HACS Installs"></a>
<a href="https://www.home-assistant.io/"><img src="https://img.shields.io/badge/Home%20Assistant-2026.7%2B-blue.svg" alt="Home Assistant"></a>
<a href="https://github.com/italo-lombardi/Home-Assistant-EntityGuard/blob/main/LICENSE"><img src="https://img.shields.io/github/license/italo-lombardi/Home-Assistant-EntityGuard?logo=gnu&logoColor=white" alt="License"></a>
<img src="https://img.shields.io/badge/coverage-100%25-brightgreen" alt="Test Coverage">
[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-ffdd00?style=flat&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/italolombardi)
[![PayPal](https://img.shields.io/badge/PayPal-00457C?style=flat&logo=paypal&logoColor=white)](https://paypal.me/ItaloLombardi)

[![Open in Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=italo-lombardi&repository=Home-Assistant-EntityGuard&category=integration)
[![Add to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=entity_guard)

Enforce desired entity state in Home Assistant via declarative rules. Replaces N hand-written auto-off / auto-lock / kill-switch automations with a single rule each, with built-in cooldowns, rate limiting, persistence, and a custom dashboard card.

![Entity Guard banner](assets/00_banner.png)

---

## Features

- **Declarative rules** -- bind 1+ target entities to a trigger and target state; integration enforces it
- **Four rule modes (fixed × dynamic, state × attribute)** -- enforce a target's **state** or an **attribute**, against either a value you **type** (*fixed*) or one read **live from a source entity** (*dynamic*, a.k.a. Follow mode):
  - **Fixed state** -- force an entity to a target state when it enters one of N trigger states
  - **Fixed attribute** -- clamp numeric attributes or match a color target (`rgb_color`, `color_temp_kelvin`)
  - **Dynamic state (Follow mode)** -- the target's on/off follows a source entity; mirror or invert. "Light follows motion" in one rule instead of two
  - **Dynamic attribute (Follow mode)** -- the target's attribute follows a value read live from a source entity
  A *dynamic* mode behaves exactly like its *fixed* counterpart (same debounce, delay, flags, rate limit, suppression, counters, status) — only the target value is read live instead of typed. Because any entity works as a source, you can **bind to a template**: create a [Template helper](https://www.home-assistant.io/integrations/template/) (e.g. a Template binary sensor whose `state` is any Jinja expression) and point a dynamic rule's source at it — the target follows your template's result.
- **Conditional flags** -- list of `(entity, match_state)` conditions AND'd; rule only fires when all match
- **Per-entity cooldown / debounce** -- avoid loop fights with the original cause
- **Per-rule rate limiter** -- cap enforcements/min; auto-suppress on overshoot to break loops
- **Domain-aware service mapping** -- light, switch, lock, cover, media_player, climate, fan, input_boolean, vacuum, valve, lawn_mower, water_heater, input_select — including non-on/off targets (climate HVAC modes, vacuum start/dock, media play/pause/stop, cover stop (as a typed custom state), input_select option, water_heater operation mode). humidifier, siren, remote, script and automation targets are driven on/off through `homeassistant.turn_on` / `turn_off` (for a `script` that runs / stops it; for an `automation` it enables / disables it)
- **Safety acknowledgment** -- explicit confirmation required for cover/lock/climate/valve rules
- **Suppress / unsuppress services** -- temporary pause without disabling the rule
- **Panic stop service** -- emergency disable of every rule + 60 min suppression
- **Master switch (Hub)** -- single global kill-switch across all rules
- **Logbook integration** -- all seven rule events (enforced, skipped, loop detected, suppressed, verified, unreachable, cancelled) are logged
- **Verify-after-enforce (on by default for new state-mode rules)** -- a Fixed state or Dynamic state rule re-reads its target after enforcing (as soon as the device reports, or after ~5 s) and retries if the device accepted the command but never changed, flagging a silently-failing device as `unreachable`; a cover, valve or lock still moving, or a vacuum / lawn mower returning, is waited for, up to 120 s (600 s for vacuum / lawn mower). It is ticked by default when you create a state-mode rule (untick to opt out); existing rules keep their setting. Toggle it from the rule's options flow or the **Verify enforcement worked** switch (`switch.<rule>_verify_enforcement_worked`) on the device page. Turning verify back **on** for a rule that had it off causes one extra automatic reload about 30 s later; the rule is inactive until that reload's startup grace ends again.
- **Skip counters** -- `sensor.<rule>_skips_today` / `_skips_total` count `entity_guard_skipped` events — the rule went to act on a target but could not (e.g. `light_off`, `source_offline`, `no_service_mapping`, `member_unavailable`). Failed commands (`service_call_failed`, `unreachable_after_retries`) are not counted, and an already-compliant target, a cooldown hit or unmet conditions fire no skip at all. Distinct from enforcement counts
- **Device-automation triggers** -- each rule device offers seven triggers in the automation editor — *enforced*, *skipped*, *loop detected*, *suppressed*, *verified*, *unreachable*, *cancelled* — no hand-typed `event` trigger needed
- **Config-entry diagnostics** -- downloadable per-rule/hub dump of config + live state, with user IDs redacted
- **Custom Lovelace card** -- per-rule status, counters, controls, a one-line reason when a rule is idle, and a per-target "needs attention" panel
- **Self-managed storage** -- no recorder dependency; cooldowns and counters survive restarts
- **No pip dependencies**
- **29 languages** -- UI translated into bg, ca, cs, da, de, el, en, es, fi, fr, hr, hu, it, ja, ko, lt, lv, nb, nl, pl, pt, ro, ru, sk, sv, tr, uk, zh-Hans, zh-Hant

---

## Installation

> **Requirements:** Home Assistant **2026.7.0 or newer** (as of 0.5.0). The Marketplace will not offer the update on older cores; upgrade Home Assistant first.

### Marketplace (Recommended)

Entity Guard is in the official Home Assistant Marketplace — no need to add a repository URL.

1. Open **Settings → Marketplace** in Home Assistant.
2. Search for **Entity Guard**.
3. Click **Install**, then restart Home Assistant.

> On Home Assistant older than 2026.11 (no built-in Marketplace), install via HACS instead — search for **Entity Guard** in HACS; it is a default repository, so no custom-repository URL is needed.

### Manual

1. Download the [latest release](https://github.com/italo-lombardi/Home-Assistant-EntityGuard/releases).
2. Copy the `custom_components/entity_guard/` folder into your `config/custom_components/` directory.
3. Restart Home Assistant.

---

## Configuration

This integration uses a config flow accessible from **Settings > Devices & Services > Add Integration > Entity Guard**.

Adding the integration takes you straight into rule creation. The **Entity Guard Hub** (global master switch) is created automatically the first time you save a rule — no separate setup step required.

### Step 1: Rule Basics

| Field | Description |
|-------|-------------|
| Rule name | A descriptive name for the rule (e.g., "Front door auto-lock") |
| Target entities | One or more entities the rule will enforce. A group helper (for example a light group) is one target and follows the group's own definition: an any-on group reads on when one member is on, an all-on group only when every member is. |
| Mode | One of four: **Fixed state** (force a state you pick), **Fixed attribute** (clamp a numeric attribute / match a color you pick), **Dynamic state (Follow mode)** (on/off follows a source entity), or **Dynamic attribute (Follow mode)** (an attribute follows a value read live from a source entity) |

![Step 1: Rule Basics](assets/02_rule_basics.png)

### Step 2a: Fixed State Mode

| Field | Default | Description |
|-------|---------|-------------|
| Trigger states | `["on"]` | One or more states that trigger enforcement |
| Target state | `off` | State to force the entity into. Only states the target can be told to reach are listed: climate `off` needs turn-off support, water_heater `off` needs on/off support. A cover is not offered `stopped` (Home Assistant never reports it). |
| Delay (seconds) | `0` | Wait this long after the trigger before enforcing (0-86400) |

![Step 2a: State Mode](assets/03a_state_mode.png)

### Step 2b: Fixed Attribute Mode

Fixed attribute mode is configured in two screens. First choose **which** attribute to enforce; the parameters screen then adapts to that choice.

**Choose the attribute**

| Field | Description |
|-------|-------------|
| Attribute | Only attributes your targets can set are offered: **light** → `brightness` (a light that can dim), `rgb_color` (a light with color), `color_temp_kelvin` (a light with color temperature); **media_player** → `volume_level` (needs volume set); **climate** or **water_heater** → `temperature` (needs a target temperature); **fan** → `percentage` (needs speed control). A target that is not loaded yet offers its domain's full list. With mixed targets the list is the union. When you edit a rule, its saved attribute stays in the list. Targets with no settable attribute (switch, cover, lock, valve, input_boolean, vacuum, …) can't use an attribute mode — the rule step rejects them; use a state rule instead. |

![Step 2b: Choose attribute](assets/03b_attribute_mode.png)

**Attribute parameters**

The fields on this screen depend on the attribute you picked.

*Numeric attributes* (`brightness`, `volume_level`, `temperature`, `percentage`) use a **clamp** model:

| Field | Description |
|-------|-------------|
| Operator | `<`, `<=`, `>`, `>=` — the comparison that triggers a clamp |
| Threshold | Numeric value compared against the live attribute |
| Target value | Value to clamp the attribute to when the rule fires |
| Delay (seconds) | Wait this long before enforcing (0-86400) |

![Step 2b: Numeric parameters](assets/03c_attribute_params_numeric.png)

*Color attributes* (`rgb_color`, `color_temp_kelvin`) use a **match** model instead — no operator or threshold, just a target the light must match:

| Field | Description |
|-------|-------------|
| Target value | RGB color (picker) or color temperature in Kelvin (slider) the light must match |
| Delay (seconds) | Wait this long before enforcing (0-86400) |

If the light is on and its current color differs from the target beyond a small tolerance, the rule calls `light.turn_on` with the target color. Lights that are off or unavailable are skipped automatically — Entity Guard will not turn them on just to enforce color. A **Test enforce** press sends anyway and switches an off light on.

![Step 2b: RGB color parameters](assets/03c_attribute_params_rgb.png)

![Step 2b: Color temperature parameters](assets/03c_attribute_params_kelvin.png)

### Step 2c: Dynamic State Mode (Follow mode)

Dynamic state binds the target's **on/off** to a live value read from a **source** entity, instead of fixed trigger/target states. It behaves exactly like Fixed state — same delay, debounce, flags, rate limit, status — only the desired on/off is read live.

| Field | Description |
|-------|-------------|
| Source entity | The entity the target(s) follow. Must not be one of the target entities. |
| Read value from | **State** (default) — use the source's on/off state. **Attribute** — use one of the source's attributes instead. If the source has no attributes to read, the form asks you to choose State. When editing a rule, the current choice is pre-selected. Changing the source while keeping **Attribute** asks you to pick one of the new source's attributes; the old source's attribute isn't carried over. |
| Source attribute | *(only when reading from an attribute)* Name of the source attribute to read. Its value is reduced to on/off: a non-zero number, an on-ish state string, or an "actively running" word (`heating`, `cooling`, `drying`, `fan`, `preheating`, `defrosting` — e.g. a thermostat's `hvac_action`) is **on**; `0`, any other word (`idle`, `off`, …), or empty is **off**. |
| Invert | Off (default) = *mirror* (source on → target on). On = *invert* (source on → target off). |
| Delay when turning on (seconds) | Wait before driving a target on (0-86400) |
| Delay when turning off (seconds) | Wait before driving a target off (0-86400) |

Source on/off (when reading the **state**) uses the same per-domain rule as the target: a `climate` source is on in `heat`/`cool`/`auto`/`heat_cool`/`fan_only`/`dry`, a `water_heater` in `eco`/`electric`/`gas`/`heat_pump`/`high_demand`/`performance` (also `vacuum` `cleaning`, `cover` `open`, `lawn_mower` `mowing`, and `media_player` `on` / `playing` / `paused` / `idle` / `buffering`; only `off` and `standby` are off). Any other source is on when its state is a number other than 0 (`1`, `1.0`, `42.5`; `0`/`0.0` are off) or one of the "on-ish" states (`on`, `home`, `open`, `unlocked`, `playing`, `active`, `cleaning`, `mowing`, `true`); anything else is off. When the source is `unavailable`/`unknown` (or a chosen source attribute is missing), the rule holds — no enforcement, no error. Enforcement is idempotent: the target changes only when its current on/off differs from the source-derived value.

Targets without on/off services are driven natively: a **lock** follows on → unlock / off → lock, a **cover** or **valve** on → open / off → close, a **vacuum** on → start / off → return to base, a **lawn mower** on → start mowing / off → dock. Lock, cover and valve targets require the safety acknowledgement. A jammed lock, or a vacuum / lawn mower in error, is never treated as compliant (or verified) — in Follow and Fixed-state rules alike.
A **climate** target needs both turn-on and turn-off support, and a **water_heater** needs on/off support. The rule step and **Add or remove target entities** reject a target list in which any target can't, and the form shows the error. Rules saved earlier are unchanged, and a target that is not loaded yet is accepted.

> **Tip — bind to a template.** Any entity can be a source, including a [Template helper](https://www.home-assistant.io/integrations/template/). Create a Template binary sensor whose `state` is any Jinja expression (combine several sensors, add time windows, whatever), then point a dynamic rule's source at that helper — the target now follows your template's result, with all of Entity Guard's debounce / delay / conditions / rate-limiting on top.

![Step 2c: Dynamic State Mode](assets/03d_dynamic_state.png)

### Step 2d: Dynamic Attribute Mode (Follow mode)

Dynamic attribute binds a target **attribute** to a live value read from a **source** entity. It behaves exactly like Fixed attribute (acts while the target is on, color matching within tolerance) — only the value is read live instead of typed.

| Field | Description |
|-------|-------------|
| Source entity | The entity the target(s) follow. Must not be one of the target entities. |
| Read value from | **State** — use the source's state as the value. **Attribute** — use one of the source's attributes. If the source has no attributes to read, the form asks you to choose State. When editing a rule, the current choice is pre-selected. Changing the source while keeping **Attribute** asks you to pick one of the new source's attributes; the old source's attribute isn't carried over. |
| Source attribute | *(only when reading from an attribute)* Name of the source attribute to read. |
| Attribute | The **target** attribute to drive (`brightness`, `volume_level`, `temperature`, `percentage`, `rgb_color`, `color_temp_kelvin`). Same per-domain attribute list as Fixed attribute (see above). |
| Delay (seconds) | Wait this long before enforcing (0-86400) |

The read value is copied to the target attribute without range scaling — make sure its range suits the target attribute (e.g. a 0–255 brightness). For whole-number attributes (`brightness`, `percentage`, `color_temp_kelvin`) a numeric value such as an `input_number`'s `128.0` is rounded to the nearest integer (`127.6` → `128`). For every numeric attribute (including `volume_level` and `temperature`) a value that is non-numeric, infinite, NaN or too large to read as a number holds the rule, and for `rgb_color` so does anything that is not a 3-number color (e.g. a state's text). Nothing is sent; `source_value_unavailable` is fired only if the value goes bad between the trigger and the enforce. A target that is on but doesn't report the bound attribute (e.g. a light with no `brightness` or `rgb_color`) also holds, with nothing sent and no skip event (a Fixed color rule skips with `attribute_unavailable` instead). The rule acts only while the target is on; a `brightness` / `percentage` source of `0` (or below) switches the target off, and when the source rises again the rule turns it back on — but only if Entity Guard switched it off; a target a person switched off waits until it is turned on; a source that is unavailable/unknown, or a missing source attribute, holds the rule. Enforcement is idempotent: the target changes only when its current attribute value differs from the live source value (color within tolerance).

![Step 2d: Dynamic Attribute Mode](assets/03e_dynamic_attribute.png)

### Step 2e: Optional Features

Tick any features to configure. Each ticked option adds a follow-up screen. Skip all to go straight to review.

| Option | Description |
|--------|-------------|
| Add extra conditions | Require flag conditions (e.g. only enforce when nobody is home, only after sunset). Leave unticked to enforce every time the trigger fires. |
| Customize loop protection | Auto-suppresses the rule if it fires more than 10 times/min by default. Tick to set your own limit, or to disable loop protection entirely. |
| Enable debounce | Cooldown after each enforcement: once the rule enforces a target, it leaves that target alone for the debounce window so it doesn't fight a quick change-back. A change inside the window is not acted on; when the window ends, the rule re-checks the target once and enforces again if it is still wrong. It does not delay the first enforcement — use Delay for that. |
| Verify enforcement worked | *(Fixed state and Dynamic state rules only; ticked by default.)* After each enforcement, confirm the target actually reached the desired state, re-command it if it didn't, and report it `unreachable` if it never gets there. Untick to opt out. |

![Step 2c: Optional Features](assets/03c_optional_features.png)

### Step 3: Flags (optional)

Define a list of `(flag entity, match state)` conditions. The rule only fires when **all** flags match. Unavailable flag entities count as a mismatch (fail-safe). A condition can't require `unavailable`, `unknown` or `none`. Such a condition could never match, so the form rejects it.

Example: a curfew flag (`input_boolean.kids_curfew == "on"`) AND a presence flag (`person.parent == "not_home"`).

![Step 3: Flags](assets/04_flags.png)

When editing a rule's flags via **Configure → Edit flag conditions**, you have four actions:

- **Add** — append the new condition to the existing list
- **Replace** — clear all existing conditions and save only the new one
- **Clear** — remove all conditions
- **Exit without changes** — leave the list as-is

**Configure → Add or remove target entities** checks the new list against the rule's mode. In a Follow rule the source entity is hidden from the target picker. In an attribute rule, if the new targets don't support the rule's attribute (e.g. a brightness rule moved to a fan), you're taken to the attribute choice with the new targets' attributes; if no target supports any settable attribute (switch, cover, lock, …), use a state rule. Nothing is saved until the edit is complete.

If a flag entity is later deleted from Home Assistant, Entity Guard surfaces a **Repair issue** (Settings → System → Repairs) so you know which rule references the missing entity. The rule will not enforce while flags cannot be evaluated. **Likewise, if a target entity — or a Dynamic rule's source entity — is renamed or removed, a Repair issue flags the rule** — a rule left watching a dead entity can no longer enforce, so you can update or remove the rule. Renaming the entity back clears the issue.

### Step 4: Advanced

| Field | Default | Description |
|-------|---------|-------------|
| Debounce enabled | `false` | Turn on the post-enforcement cooldown: after each enforcement the target is left alone for the debounce window, then re-checked once when the window ends |
| Debounce (seconds) | `60` | Cooldown length after each enforcement (0-86400). A change inside the window is not acted on until the window ends; then the target is re-checked and corrected if still wrong |
| Max enforcements per minute | `10` | Auto-suppresses the rule for 15 minutes if exceeded. Set to `0` to disable the rate limiter entirely. |

![Step 4: Advanced](assets/05_advanced.png)

### Step 5: Safety Acknowledgment (cover / lock / climate / valve only)

If any target entity is in the `cover`, `lock`, `climate`, or `valve` domain, you must check the safety acknowledgment box before the rule can be saved. This is a deliberate seatbelt against rules that physically move things. The acknowledgment is per domain: adding a target from a safety domain the rule hasn't confirmed yet (e.g. a lock to a cover rule) asks again, and removing a domain's last target drops its acknowledgment, so adding it back later asks again. Rules confirmed before this change keep their current domains confirmed.

![Step 5: Safety Acknowledgment](assets/06_safety_ack.png)

### Step 6: Preview

Review the assembled rule before saving. Confirm to create the config entry. The Entity Guard Hub is created automatically alongside your first rule.

![Step 6: Preview](assets/07_preview.png)

---

## Entities created per rule

Entity IDs below are the ones Home Assistant creates for an English-language install: the rule name slug plus the entity's English name (`<rule>` = the rule name slug, e.g. `front_door_auto_lock`). If your Home Assistant language is one with native entity IDs (e.g. German, French, Spanish), the suffix comes from the translated name instead. If you renamed an entity, use your own ID. Check the entity's settings for its real ID.

**Controls** (device page → Configuration)

| Entity | Description |
|--------|-------------|
| `switch.<rule>_enabled` | Turn this rule on or off |
| `switch.<rule>_debounce_enabled` | Turn the debounce cooldown on or off |
| `switch.<rule>_verify_enforcement_worked` | Verify-after-enforce on/off. Fixed state and Dynamic state rules only. Changing it reloads the rule |
| `number.<rule>_delay_seconds` | Delay before enforcing. Not created for Dynamic state rules |
| `number.<rule>_delay_when_turning_on_seconds` / `number.<rule>_delay_when_turning_off_seconds` | Dynamic state rules only: delay before driving a target on / off (they replace `delay_seconds`) |
| `number.<rule>_debounce_seconds` | Debounce window length |
| `number.<rule>_max_enforcements_per_minute` | Per-rule rate limit (set `0` to disable) |
| `button.<rule>_reset_cooldowns` | Ends all cooldowns for this rule now and re-checks each target whose cooldown it ended, once, as when a cooldown ends on its own (nothing is sent while the rule is disabled, the master is off, the rule is suppressed, its conditions are unmet or startup grace is running). Also switches off any active `recently_enforced*` pulse early. Does not touch suppression, counters or an `error` status |
| `button.<rule>_test_enforce` | Force an enforcement once (for testing) |
| `button.<rule>_clear_suppression` | End an active suppression now (same as `entity_guard.unsuppress`) |
| `button.<rule>_clear_history_counters` | Same as `entity_guard.clear_history` (see [Services](#services)) |

**Sensors**

| Entity | Description |
|--------|-------------|
| `binary_sensor.<rule>_armed` | ON while the status is `armed` (enabled, master on, conditions met, nothing in flight) |
| `binary_sensor.<rule>_active` | ON while a service call is in flight (status `enforcing`). |
| `binary_sensor.<rule>_in_cooldown` | ON while the status is `cooldown` |
| `binary_sensor.<rule>_pending` | ON while the status is `pending` (a delayed enforcement is counting down) |
| `binary_sensor.<rule>_recently_enforced` | ON for 30 s after any enforcement; pulses off→on on repeated enforce. Attributes: `rule_name`, `target_entities`, `target_entity_names`, `target`, `delay_seconds` (follow rules: `target` is the live desired value — `on`/`off` for Dynamic state, the source value for Dynamic attribute — and, for Dynamic state, `delay_seconds` is the turn-on/turn-off delay for that direction; Dynamic attribute has one delay) |
| `binary_sensor.<rule>_recently_enforced_verified` | Verify on only: ON for 30 s after `entity_guard_enforced_verified`. Same attributes as `recently_enforced` |
| `binary_sensor.<rule>_recently_enforced_unreachable` | Verify on only: ON for 30 s after `entity_guard_enforced_unreachable`. Same attributes as `recently_enforced` |
| `binary_sensor.<rule>_recently_enforced_cancelled` | Verify on only: ON for 30 s after `entity_guard_enforced_cancelled`. Same attributes as `recently_enforced` |
| `sensor.<rule>_status` | Enum, one of 11 values — see [Status state machine](#status-state-machine) and [Status sensor attributes](#status-sensor-attributes) |
| `sensor.<rule>_last_enforced` | Timestamp of the last successful enforcement |
| `sensor.<rule>_enforcements_today` | Resets at local midnight |
| `sensor.<rule>_skips_today` | Skipped events today (see Skip counters above). Resets at local midnight |

The three verify-only binary sensors exist only while verify is on. Turning verify off disables them (they are not deleted), and turning it back on re-enables them.

**Diagnostic** (device page → Diagnostic; enabled by default unless noted)

| Entity | Description |
|--------|-------------|
| `sensor.<rule>_enforcements_total` | Lifetime enforcement count. Attributes: `counter_since` (ISO timestamp when the window opened — rule creation or last **Clear history (counters)**), `counter_days` (whole days from `counter_since` to now) |
| `sensor.<rule>_skips_total` | Lifetime skip count (reset by **Clear history (counters)**) |
| `sensor.<rule>_cooldown_remaining` | Seconds left when the cooldown started (written at cooldown start, 0 when it ends; it does not count down) |
| `sensor.<rule>_cooldown_ends` | Timestamp of when the cooldown ends (latest per-target end on multi-target rules); unknown when no cooldown; Home Assistant renders a live countdown. Per-target ends: the status sensor's `cooldown_ends` attribute (see [Status sensor attributes](#status-sensor-attributes)) |
| `sensor.<rule>_suppressed_until` | Timestamp when suppression ends. Attribute `reason`: `manual`, `loop_protection` or `unreachable_loop` |
| `sensor.<rule>_safety_status` | `acknowledged` / `not_acknowledged`. Created only for rules with a cover, lock, climate or valve target; disabled (not deleted) if the rule's last such target is removed. Adding such a target back causes one extra automatic reload about 30 s later; the rule is inactive until that reload's startup grace ends again |
| `sensor.<rule>_rule_id` | **Disabled by default** — enable it in the entity registry. Stable rule ID (a UUID): the `rule_id` on every `entity_guard_*` event and in `list_rules`. Use it to filter automations instead of the rule name. It is not the card's `rule_id` (that is the config entry ID — pick the rule in the card editor instead) |

> The `number.*` sliders (delay, debounce, max enforcements) persist their values across Home Assistant restarts and reloads. Adjusting a slider takes effect immediately and survives a restart. Opening the rule's options flow shows each slider's current (persisted) value, and saving only changes the fields you edit — an unedited slider keeps its value.

---

## Hub entity (global)

| Entity | Description |
|--------|-------------|
| `switch.entity_guard_hub_master_enabled` | Global kill-switch. When off, every rule reports `master_disabled` and enforces nothing automatically (Test enforce still runs). |

---

## Status state machine

`sensor.<rule>_status` reports one of eleven values. The highest-priority match wins:

1. `enforcing` -- a service call is in flight
2. `master_disabled` -- hub master switch is OFF
3. `disabled` -- per-rule `enabled=OFF`
4. `pending` -- delayed enforcement armed, waiting on the delay
5. `verifying` -- verify on: a command was sent and the rule is waiting to confirm the target reached the desired state
6. `starting` -- inside the startup grace window after Home Assistant starts or the rule reloads (a rule that is switched off shows `disabled` / `master_disabled` instead)
7. `error` -- 3+ consecutive failed enforcement service calls (the call raised, e.g. an unreachable device, or hung past the 30 s timeout). Sticky: it stays through skips, condition changes, cooldown, delays and suppression, and it survives switching the rule or the master off and on and a restart (while off, `disabled` / `master_disabled` shows instead). A target fixed by hand does not clear it. It clears after one successful Entity Guard enforcement, or via `clear_history`. See [Behavior reference §10](BEHAVIOR_REFERENCE.md#10-debounce-cooldown-and-sticky-error).
8. `suppressed` -- suppression active (suppress service, card button, `panic_stop`, or loop protection)
9. `conditional` -- one or more conditions do not match
10. `cooldown` -- post-enforcement debounce cooldown active
11. `armed` -- conditions match, watching

A sticky `error` outranks `pending`. A Test enforce's verify on a disabled / master-off rule shows `verifying` over `disabled` / `master_disabled`. A suppression cancels pending enforcements and ends open automatic verifies, so `pending` / `verifying` show on a suppressed or starting rule only for a Test enforce, which bypasses both.

### Status sensor attributes

`sensor.<rule>_status` also carries the rule's live details as attributes:

| Attribute | Meaning |
|-----------|---------|
| `suppression_reason` | Why the rule is suppressed: `manual` (suppress service, card or `panic_stop`), `loop_protection` (rate limit), `unreachable_loop` (dead-device kill-switch), or `null`. Same value as the `reason` attribute on `sensor.<rule>_suppressed_until`. Use either to tell a loop suppression from a manual one |
| `flags` | One entry per condition: `entity`, `required`, `current`, `matches` (`true` / `false`) |
| `consecutive_errors` / `last_error` | Failed service calls in a row (3 = `error`) and the last error message |
| `target_outcomes` | Per target: `outcome` (`ok` / `skipped` / `failed`), `reason`, `error`, `at`, and `members` for a `member_unavailable` skip. Not recorded in history |
| `target_compliance` | Per target: `true` (compliant), `false` (the rule would enforce it) or `null` (not judged, e.g. target or source offline). The card's ✓ / ⚠ comes from this — see [Behavior reference §11](BEHAVIOR_REFERENCE.md#11-per-target-compliance-target_compliance). Not recorded in history |
| `follow_desired_state` | Dynamic state rules: per target, the state it should be in, in the target domain's own words (lock `unlocked`/`locked`, cover and valve `open`/`closed`, vacuum `cleaning`/`docked`, lawn_mower `mowing`/`docked`, everything else `on`/`off`). `null` if the source is offline or the rule is not Dynamic state. Not recorded in history |
| `pending_enforcement_due` | Per target with a delayed enforce counting down: when it fires (ISO time). Not recorded in history |
| `cooldown_ends` | Per target in cooldown: when the cooldown ends (ISO time). Not recorded in history. The latest end is also `sensor.<rule>_cooldown_ends`. |
| `last_triggered_by` / `last_triggered_entity` | The HA user ID behind the change that triggered the last enforcement (`null` if not known) and the target it acted on |
| `mode`, `target_entities`, `target_state`, `trigger_states`, `attribute` | The rule's configuration |
| `source_entity`, `follow_invert`, `follow_desired_on` | Dynamic rules: the source, invert, and the on/off the source currently asks for (`follow_desired_on` is `null` if the source is offline or the rule is not Dynamic state) |
| `attribute_desired_value` | Attribute rules: the value being enforced (Dynamic attribute: the live source value, `null` when unavailable) |
| `delay_seconds`, `delay_on_seconds`, `delay_off_seconds`, `debounce_enabled`, `debounce_seconds`, `verify_enabled`, `rate_limit_enabled`, `max_enforcements_per_minute` | Current settings |

---

## Services

| Service | Description |
|---------|-------------|
| `entity_guard.suppress` | Pause a rule for `duration_minutes` (1-1440). Auto-resumes. |
| `entity_guard.unsuppress` | Resume a suppressed rule immediately. |
| `entity_guard.list_rules` | Return a status summary of every rule (response service): `rule_id`, `name`, `target_entities`, `mode`, `status`, `enabled`, `suppressed_until`. For the full configuration, download the rule's diagnostics. |
| `entity_guard.clear_history` | Reset a rule's counters (enforcements and skips, today and total), last-enforced, cooldowns, rate-limit window and `recently_enforced*` pulses, and clear an `error` status. Suppression is kept. Same as the rule's **Clear history (counters)** button. |
| `entity_guard.panic_stop` | Disable every rule, clear all cooldowns, suppress 60 min, turn off the master switch. Turning the switches back on does not lift the suppression — see [Behavior reference §12](BEHAVIOR_REFERENCE.md#12-panic-stop). |

> **Suppress vs Unsuppress**: `unsuppress` has a dedicated button on each rule's device page and card.
> `suppress` requires a service call (Developer Tools → Services, or an automation) because it takes a
> `duration_minutes` parameter — buttons cannot accept input. Use the card's **Suppress 1h** button for
> a quick 60-minute suppress, or call the service directly for a custom duration.

---

## Events

Every rule action fires a Home Assistant event. Full payloads: [Behavior reference §2](BEHAVIOR_REFERENCE.md#2-the-seven-events) and the [event payload reference](AUTOMATION_EXAMPLES.md#event-payload-reference).

| Event | Fired when |
|-------|------------|
| `entity_guard_enforced` | The rule sent a command to a target and the service call returned without error. With verify on this is provisional — wait for `entity_guard_enforced_verified` |
| `entity_guard_skipped` | The rule went to act on a target but did not, or the command failed (see `reason` below) |
| `entity_guard_loop_detected` | Loop protection tripped and the rule auto-suppressed itself for 15 min. `cause` is `rate_limit` (more than `max_enforcements_per_minute` enforcements in 60 s) or `unreachable_loop` (verify on: a target never reached the desired state after 5 self-heal cycles) |
| `entity_guard_suppressed` | Rule suppressed manually (suppress service, card button, or `panic_stop`) — automatic suppression fires `entity_guard_loop_detected` instead |
| `entity_guard_enforced_verified` | Verify on: the target reached the desired state (`attempts` = commands this cycle sent: 1 = the original command, N+1 = after N corrective retries) |
| `entity_guard_enforced_unreachable` | Verify on: the target never reached the desired state after 2 corrective retries, although no service call raised |
| `entity_guard_enforced_cancelled` | Verify on: a verify cycle was abandoned before a verdict; `reason` says why (see [Behavior reference §4](BEHAVIOR_REFERENCE.md#4-cancelled--the-six-reasons)) |

All seven have Logbook entries. An already-compliant target, a cooldown hit, unmet conditions or an active suppression fire no event at all.

`entity_guard_skipped` carries a `reason` field:

| `reason` | Meaning |
|----------|---------|
| `no_service_mapping` | No service known for the target's domain/attribute (also: an attribute rule's target outside that attribute's domain, e.g. a fan in a brightness rule). Also raises a Repair issue, except when that target's domain has its own service mapping (e.g. a fan or a lock in a brightness rule), which only skips |
| `service_call_failed` | The enforcing service call raised, OR did not return within the 30 s enforcement timeout (hung integration). Counts toward `error` |
| `member_unavailable` | Group target: the group already reads the desired state, but a dead member raised when commanded. Not counted as a failure; `members` lists the dead members |
| `unreachable_after_retries` | Verify on: the target never reached the desired state after the corrective retries. Fired together with `entity_guard_enforced_unreachable`, once per dead-device streak |
| `source_offline` | Dynamic state rule: the source went `unavailable`/`unknown` between the trigger and the enforce; nothing sent |
| `source_value_unavailable` | Dynamic attribute rule: the source (or its chosen attribute) had no value at enforce time; nothing sent |
| `source_is_target` | Dynamic rule whose target is also its source (the config flow prevents this; defensive) |
| `light_off` | Attribute rule (fixed or Follow, numeric or color): target light is off (not turned on to set the attribute) — automatic enforcement only; Test enforce sends anyway |
| `target_off` | Attribute rule (fixed or Follow): target fan is off, media player is off or in standby, or climate / water heater is off (not turned on to set the attribute) — automatic enforcement only; Test enforce sends anyway |
| `light_unavailable` | Color rule: target light is `unavailable`/`unknown` |
| `attribute_unavailable` | Color rule: target's color attribute is missing/unreadable |

---

## Examples

### Light follows motion (Dynamic state)

| Setting | Value |
|---------|-------|
| Target entities | `light.hallway` |
| Mode | Dynamic state (Follow mode) |
| Source entity | `binary_sensor.hallway_motion` |
| Read value from | State |
| Invert | off (mirror) |
| Delay (seconds) | `0` |

Motion `on` → light on; motion `off` → light off. Replaces the previous two-rule setup (one turn-on rule, one turn-off rule). Add a delay (Delay when turning off) to hold the light briefly after motion clears.

### Nursery light follows a template helper (Dynamic state)

| Setting | Value |
|---------|-------|
| Target entities | `light.nursery` |
| Mode | Dynamic state (Follow mode) |
| Source entity | `binary_sensor.nursery_should_be_on` (a Template helper) |
| Read value from | State |
| Invert | off (mirror) |

`binary_sensor.nursery_should_be_on` is a [Template binary sensor](https://www.home-assistant.io/integrations/template/) whose state is any Jinja expression (e.g. "someone home AND after sunset AND before 22:00"). The nursery light's on/off follows that result — a single dynamic-state rule binds a light to an arbitrarily complex template.

### Under-cabinet lights track the main light's brightness (Dynamic attribute)

| Setting | Value |
|---------|-------|
| Target entities | `light.under_cabinet` |
| Mode | Dynamic attribute (Follow mode) |
| Source entity | `light.kitchen_main` |
| Read value from | Attribute |
| Source attribute | `brightness` |
| Attribute (target) | `brightness` |

While `light.under_cabinet` is on, its brightness tracks `light.kitchen_main`'s `brightness` attribute live. The value is copied as-is (both are 0–255 brightness), so the two lights stay in sync. Pair with a Dynamic state rule on the same source if you also want the under-cabinet light to turn on/off with the main light.

### Exhaust fan opposite a humidity switch (Dynamic state, invert)

| Setting | Value |
|---------|-------|
| Target entities | `switch.bathroom_fan` |
| Mode | Dynamic state (Follow mode) |
| Source entity | `input_boolean.humidity_ok` |
| Read value from | State |
| Invert | on |

When humidity is OK the fan is off; when not OK (`input_boolean.humidity_ok` off) the fan turns on — invert flips the state direction.

### Auto-lock front door 10 seconds after unlock

| Setting | Value |
|---------|-------|
| Target entities | `lock.front_door` |
| Mode | Fixed state |
| Trigger states | `unlocked` |
| Target state | `locked` |
| Delay (seconds) | `10` |
| Debounce | enabled, 30s |
| Safety acknowledged | yes |

### Keep the thermostat on heat in winter

| Setting | Value |
|---------|-------|
| Target entities | `climate.living_room` |
| Mode | Fixed state |
| Trigger states | `off`, `cool`, `auto` |
| Target state | `heat` |
| Flags | `input_boolean.winter_mode == on` |
| Safety acknowledged | yes |

Non-on/off target states now resolve to the right domain service: `heat` calls `climate.set_hvac_mode` with `hvac_mode: heat` (climate `off` still uses `climate.turn_off`). The same mechanism drives `vacuum`, `valve`, `media_player`, `input_select`, `water_heater`, `lawn_mower`, and `cover` stop. Climate rules require the safety acknowledgment (see Step 5).

### Kids' TV off after curfew

| Setting | Value |
|---------|-------|
| Target entities | `media_player.kids_tv` |
| Mode | Fixed state |
| Trigger states | `on`, `playing`, `paused` |
| Target state | `off` |
| Flags | `input_boolean.kids_curfew == on` |

### Diffuser low-water lockout

| Setting | Value |
|---------|-------|
| Target entities | `switch.diffuser_mist` |
| Mode | Fixed state |
| Trigger states | `on` |
| Target state | `off` |
| Flags | `binary_sensor.diffuser_water_low == on` |

### Brightness clamp at night

| Setting | Value |
|---------|-------|
| Target entities | `light.kids_bedroom` |
| Mode | Fixed attribute |
| Attribute | `brightness` |
| Operator | `>` |
| Threshold | `64` |
| Target value | `64` |
| Flags | `input_boolean.night_mode == on` |

### Force living-room lights to warm white after sunset

| Setting | Value |
|---------|-------|
| Target entities | `light.living_room_lamps` |
| Mode | Fixed attribute |
| Attribute | `color_temp_kelvin` |
| Target value | `2700` |
| Delay (seconds) | `0` |
| Flags | `sun.sun == below_horizon` |

### Lock accent strip to red

| Setting | Value |
|---------|-------|
| Target entities | `light.accent_strip` |
| Mode | Fixed attribute |
| Attribute | `rgb_color` |
| Target value | `[255, 0, 0]` |
| Delay (seconds) | `0` |

---

## Lovelace card

The custom card auto-registers when the integration loads. Add it to a dashboard with:

```yaml
type: custom:entity-guard-card
rule_id: <config_entry_id>
title: "Living Room"        # optional override
show_stats: true             # default: true  (enforcement counters)
show_last_enforced: true     # default: true
show_entities: true          # default: true
show_conditions: false       # default: false
show_config: false           # default: false (mode, source, delay, debounce, verify, loop protection)
show_actions: false          # default: false
```

The card shows:
- Rule name and color-coded status badge (armed / pending / enforcing / verifying / cooldown / conditional / suppressed / error / disabled / master_disabled / starting)
- A one-line **reason** under the badge when the rule is idle for a known cause: `conditional` → "Waiting on: &lt;entity&gt; = &lt;required&gt;" (first unmet flag); `cooldown` → "Cooldown 42 s", **counting down live every second** (the line hides once the countdown reaches 0, until the status updates); `suppressed` → "Suppressed until 15:30 **(12 min 4 s)** — &lt;reason&gt;", with the remaining time **ticking down live**; `master_disabled` → "Master switch off". (`error` keeps its existing red banner.)
- Enforcement counters (today / total) — togglable via `show_stats`
- Last enforced timestamp — togglable via `show_last_enforced`
- Bound entities with compliance state (✓ compliant / ⚠ violation / no mark = not judged: target offline, follow source offline, an attribute rule (fixed or follow, numeric or color) whose target is off (light or fan not on, media player off or standby, climate or water heater off) or whose attribute is missing or non-numeric, or a target still moving (cover/valve opening or closing, lock locking or unlocking, vacuum or lawn mower returning) inside its cap). The verdict comes from the engine (the status sensor's `target_compliance` attribute), so it uses the same tolerances (rgb ±10 per channel, color temperature ±50 K), operator/threshold, and follow on-states as enforcement; a jammed lock or an errored vacuum / lawn mower is always ⚠. State values show translated labels where HA's device_class provides one — `Clear (off)`, `Detected (on)` — or label-only when the label is just a capitalised raw value (`Off`); non-compliant rows translate both sides: `Detected (on) → Clear (off) ⚠`. For follow rules the desired side is the target's own state word (`Locked → Unlocked ⚠`, `Open → Closed ⚠`, `Cleaning → Docked ⚠`), published by the engine as `follow_desired_state`. **Clicking any entity row opens the HA more-info dialog for that entity.** When status is `pending`, a live countdown row appears under each entity that is awaiting enforcement — e.g. `⏱ Enforcing in 14 s` — ticking every second and disappearing once the rule fires or conditions clear.
- Optional **Conditions** section (`show_conditions: true`) — lists each flag with current vs required state translated the same way; useful when status is `conditional`. **Each condition row is also clickable** (opens more-info for the flag entity). With `show_conditions: false` the section stays hidden; a `conditional` rule still explains itself through the reason line, which names the first unmet condition.
- A **"Targets needing attention"** panel appears automatically when a bound target's last enforcement **failed** (service error), hit a **misconfiguration** (`no_service_mapping` — a target whose state can't be driven), or reached a group whose **members are offline** (`member_unavailable` — the group as a whole reached the desired state, but some members could not be commanded). Each row shows the target, the outcome, and the reason/error on hover. For a group with offline members, the row lists those members by name under the target (up to 3, then "+N more"), and the hover reads "Offline members: …". Failed rows are marked ⚠, the others ⊘. Benign/transient waits (target off, source offline) are not listed, and the panel self-hides once every target is healthy.
- Optional **Configuration** section (`show_config: true`) — shows Mode, Source entity (dynamic rules), Invert (dynamic state rules, only when on), Tracked attribute (attribute rules), Delay (split into on/off for dynamic state rules), Debounce ("disabled" when off), Verify (state-mode rules), and Loop protection ("suppress >N/min (15 min)" when on, "Off" when off) for the rule.
- Optional action buttons (Test Enforce, Reset Cooldowns when active, Clear history (counters), Unsuppress while the rule is suppressed, Suppress 1h)

**Normal state — rule idle**

![Card: idle state](assets/10_card_idle.png)

**Armed state — rule watching**

![Card: armed state](assets/11_card_armed.png)

**Suppressed state**

![Card: suppressed](assets/12_card_suppressed.png)

**Actions panel open**

![Card: actions](assets/13_card_actions.png)

**Card editor**

![Card editor](assets/14_card_editor.png)

### Dashboard Example

![Dashboard with multiple rules](assets/15_dashboard.png)

---

## Automations

See **[AUTOMATION_EXAMPLES.md](AUTOMATION_EXAMPLES.md)** for a full library of copy-paste automation examples covering notifications, rule control, enforcement reactions, and dashboard counters.

Quick reference — three most common patterns:

### Trigger picker (Home Assistant 2026.7.0+, recommended)

All seven rule events are pickable from the automation editor — no YAML. Add trigger → Entity Guard → pick an event; leave **Rule** empty for any-rule, or scope to one.

![Trigger picker](assets/16_trigger_picker.png)

```yaml
automation:
  alias: Notify on any rule event
  triggers:
    - trigger: entity_guard.unreachable      # any rule goes unreachable
    - trigger: entity_guard.enforced
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: "{{ trigger.event_type }}: {{ trigger.event_data.rule_name }}"
```

> Needs HA 2026.7.0+. On older cores use the event-based patterns below.

### Notify when a rule enforces (event-based, rename-safe)

Filter by `rule_id` from `sensor.<rule>_rule_id` (enable it in the entity registry first).

```yaml
automation:
  alias: Notify on enforcement
  trigger:
    - platform: event
      event_type: entity_guard_enforced
      event_data:
        rule_id: "54a6b7be-5da0-43cc-b7f1-2cc5ec03e98e"
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: >
          {{ trigger.event.data.rule_name }} enforced
          {{ trigger.event.data.target_entity_id }} → {{ trigger.event.data.target }}
```

### Trigger on recently_enforced sensor (state-based)

`binary_sensor.<rule>_recently_enforced` turns ON for 30 seconds after any enforcement and pulses off→on on repeated fires.

```yaml
automation:
  alias: React to enforcement
  trigger:
    - platform: state
      entity_id: binary_sensor.my_rule_recently_enforced
      to: "on"
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: >
          {{ state_attr('binary_sensor.my_rule_recently_enforced', 'rule_name') }}
          enforced {{ state_attr('binary_sensor.my_rule_recently_enforced', 'target_entities') | join(', ') }}
          → {{ state_attr('binary_sensor.my_rule_recently_enforced', 'target') }}
```

---

## FAQ

**Q: Does this integration require the Recorder component?**
A: No. Entity Guard uses its own `.storage` file for cooldowns and counters. Counters survive HA restarts.

**Q: What happens at HA startup?**
A: Rules are dormant for the first 60 seconds (startup grace). After that, every armed rule re-evaluates against current state and enforces if needed.

**Q: Multiple rules on the same entity -- what happens?**
A: They run independently. The per-rule rate limiter catches any thrash.

**Q: A rule keeps fighting an automation. How do I diagnose?**
A: Watch for the `entity_guard_loop_detected` event in Logbook -- the rate limiter will auto-suppress the rule and fire it. Either raise `max_enforcements_per_minute`, add a debounce, or fix the conflicting automation.

**Q: How do I get notified when a rule fires?**
A: Three options — see the [Automations](#automations) section for full YAML examples. On HA 2026.7.0+, pick any rule event straight from the automation editor's trigger list (Entity Guard triggers, any-rule or scoped). On older cores, listen to the `entity_guard_enforced` event (filter by `rule_id` for rename-safe targeting) or use the `binary_sensor.<rule>_recently_enforced` sensor as a state-change trigger. Entity Guard sends no enforcement notifications of its own — you already have a notify service. It does raise a Home Assistant persistent notification (the sidebar bell) in two cases: when loop protection auto-suppresses a rule (alongside `entity_guard_loop_detected`; one notification per rule, replaced on a repeat trip), and when saved rule state can't be loaded or migrated at startup (counters and cooldowns are reset). These stay until you dismiss them — unsuppressing the rule or the suppression ending does not remove the loop notification.

**Q: Does the test_enforce button do a dry-run?**
A: No -- it actually runs the configured enforcement. It bypasses the conditions and an attribute rule's off-target skip, so it switches an off light or fan on. Use it on test entities or while the rule's `enabled` switch (or the hub master) is off: the command still runs, the rule stays disabled, and no verify verdict follows. The presser's user is recorded on the press's own `enforced` event (`user_id`, and `last_triggered_by`); with verify on, the retries inside that test run carry the same user. Retries of an automatic enforcement are attributed to Entity Guard (null).

**Q: Why no `==` / `!=` operators in attribute mode?**
A: Float precision. `state == 0.5` is false more often than you'd expect on real sensor reports. Use `<=` / `>=` instead.

**Q: Can I suppress a rule indefinitely?**
A: No -- `suppress` requires a duration. For permanent pause, turn the rule's `enabled` switch off.

**Q: How do I read all sensor values in templates?**
A: Use `states()` for the main value and `state_attr()` for attributes. Examples: `{{ state_attr('sensor.front_door_auto_lock_status', 'cooldown_ends') }}` returns each target's cooldown end time; `{{ state_attr('sensor.front_door_auto_lock_status', 'last_error') }}` returns the last failure message. All status attributes are listed under [Status sensor attributes](#status-sensor-attributes).

---

## Contributing

Contributions are welcome! Please:

1. Fork the repository.
2. Create a feature branch (`git checkout -b feature/my-feature`).
3. Commit your changes with clear commit messages.
4. Open a Pull Request against `main`.

### Development Setup

```bash
git clone https://github.com/italo-lombardi/Home-Assistant-EntityGuard.git

python -m venv venv
source venv/bin/activate

pip install homeassistant pytest pytest-homeassistant-custom-component
```

### Running Tests

```bash
python -m pytest tests/ -v
```

### Guidelines

- Follow the [Home Assistant integration development guidelines](https://developers.home-assistant.io/).
- Add translations for any new user-facing strings.
- Write tests for new functionality.
- Keep PRs focused -- one feature or fix per PR.

---

## Sibling integrations

Other Home Assistant integrations by the same author:

| Integration | Description |
|-------------|-------------|
| [Entity Availability](https://github.com/italo-lombardi/Home-Assistant-EntityAvailability) | Monitor entity availability by group — tracks offline entities, availability history, and degraded states with a custom dashboard card |
| [Entity Distance](https://github.com/italo-lombardi/Home-Assistant-EntityDistance) | Tracks distance between 2–5 HA entities (persons, devices, zones) — direction, closing speed, ETA, proximity, group sensors |
| [Entity State Tracker](https://github.com/italo-lombardi/Home-Assistant-EntityStateTracker) | Tracks time-in-state and transitions across time frames — per-state breakdowns and compliance scoring, with a custom card |
| [Fuel Compare](https://github.com/italo-lombardi/Home-Assistant-FuelCompare) | Live fuel prices from 36 providers across 30 countries |
| [WashWise](https://github.com/italo-lombardi/Home-Assistant-WashWise) | Decide whether to wash your car, bike, or solar panels based on the weather forecast — verdict, 0–100 score, and per-day breakdown |
| [DashSnap](https://github.com/italo-lombardi/DashSnap) | Record or screenshot any web page via headless Chromium — HA dashboards, Grafana, public pages; HA Add-on or Docker |
| [DashSnap Integration](https://github.com/italo-lombardi/DashSnap-Integration) | Trigger DashSnap recordings and screenshots from HA automations and scripts |

---

## License

GPL-3.0. See `LICENSE`.
