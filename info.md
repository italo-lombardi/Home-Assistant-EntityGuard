# Entity Guard for Home Assistant

Declarative state-enforcement rules. Bind one or more entities to a rule that defines a trigger condition and a desired target state — Entity Guard enforces it automatically, with cooldowns, suppression, rate limiting, and a custom dashboard card.

## What's new in 0.6.0

- **Upgrade warning: Follow rules now drive locks, covers, valves, vacuums and lawn mowers** -- they call each domain's own service (for example `lock.unlock` / `lock.lock`) instead of a turn on / off that Home Assistant ignored. These rules did nothing before. After the upgrade they act at the first sweep, about 60 s after Home Assistant starts, wherever the target does not match the source: a lock can unlock, a cover can open. Review or disable such rules first.
- **Follow sources are read per domain** -- a `climate` or `water_heater` source in a running mode now reads on, and a numeric source such as `1.0` or `42.5` reads on (`0` reads off). A rule with such a source may drive its target the other way after the upgrade.
- **The red `error` status is sticky** -- after 3 failed enforcements in a row the rule stays `error`, also across restarts. One successful enforcement or **Clear history (counters)** clears it. Fixing the target by hand does not.
- **Attribute rules no longer turn an off target on** -- a brightness, color, volume, temperature or percentage rule leaves an off target alone and skips (`light_off` or `target_off`) until it is on again. A Follow brightness or percentage rule that switched its target off because the source dropped to `0` still turns it back on.
- **A jammed lock, or a vacuum / lawn mower in `error`, is never compliant** -- Entity Guard re-sends its command by design. The re-sending is bounded by the verify retries or, with verify off, the rate limit.
- **Verify waits for a moving target** -- a cover or valve still opening or closing, a lock still locking or unlocking, or a vacuum / lawn mower returning is waited for (up to 120 s, 600 s for vacuum / lawn mower) instead of being retried.
- **Clearer verify outcomes** -- turning the master switch off mid-verify, or an offline target or follow source, now ends the cycle as `cancelled` (`master_off`, `target_offline`, `source_offline`) instead of silently or as `verified`.
- **Card and sensors** -- a new `sensor.<rule>_cooldown_ends` timestamp, a `target_compliance` attribute on the status sensor that the card now uses for its ✓ / ⚠ marks, and an Unsuppress button on the card.

## What's new in 0.5.0

- **Any-rule automation triggers** -- all seven rule events (enforced, skipped, loop detected, suppressed, verified, unreachable, cancelled) are pickable straight from the automation editor. Leave the **Rule** field empty to fire for *any* rule, or scope to one -- no hand-typed `event` trigger, no `rule_id` lookup.
- **BREAKING: minimum Home Assistant is now 2026.7.0** (was 2024.1.0) -- required for the single-generation trigger platform. On older cores, stay on 0.4.x or use the event-based automation patterns.

## What's new in 0.4.0

- **Dynamic rule modes (Follow mode)** -- a rule's target value can be read live from a source entity instead of typed; "light follows motion" is now one rule, not two. Fixed and Dynamic variants of both state and attribute modes.
- **Per-target outcome visibility** -- a failure on one target no longer hides behind the rule-wide status; the card shows a "Targets needing attention" panel.
- **Verify-after-enforce (on by default for new state-mode rules)** -- a state-mode rule re-reads its target after enforcing, retrying if the device accepted the command but silently never changed, then flags it as unreachable. **Verify enforcement worked** is ticked when you create the rule; untick it to opt out.
- **Skip counters** -- `sensor.<rule>_skips_today` / `_skips_total` count declined enforcements, separate from the enforcement counters.
- **Device-automation triggers** -- build "When [rule] enforced / skipped / detected a loop / suppressed / verified / unreachable / cancelled" automations visually, without a hand-typed `event` trigger (*cancelled* was added in 0.4.2).
- **Config-entry diagnostics** -- a downloadable structured dump of a rule's (or the hub's) config and live state, with user identifiers redacted.

## What's new in 0.2.7

- **`counter_since` / `counter_days` attributes** on the total-enforcements sensor. Card templates can now show "156 enforcements · since Mar 12 (118 days)". Backfilled from rule creation on upgrade; reset by **Clear History**.
- **Card condition rows now refresh live** when flags change while status stays `conditional` (previously the row's `current` value could go stale until status transitioned).

## What's new in 0.2.5

- **`binary_sensor.<rule>_recently_enforced`** — turns `on` for 30 s after any enforcement and pulses `off → on` on repeated fires, so automations re-trigger reliably. Enabled by default. Exposes `rule_name` attribute for automation templates.
- **`sensor.<rule>_rule_id`** — stable rule ID (a UUID): the same `rule_id` carried on every `entity_guard_*` event and returned by `list_rules`, for rename-safe automation filtering. It is not the card's `rule_id` (that is the config entry ID). Enable in entity registry. (*Since 0.5.0; before that, the sensor showed the config entry ID.*)
- **Automation examples** — see [AUTOMATION_EXAMPLES.md](https://github.com/italo-lombardi/Home-Assistant-EntityGuard/blob/main/AUTOMATION_EXAMPLES.md) for a full copy-paste library.

## Features

- **Multi-entity rules** — one rule binds 1+ target entities, each evaluated independently
- **Four modes** — Fixed state (force an entity to a target state, including non-on/off targets like climate HVAC modes, vacuum, media transport, input_select options, water_heater modes), Fixed attribute (clamp brightness/volume/temperature/percentage or match a color), and the Dynamic (Follow mode) counterparts that read the target value live from a source entity
- **Conditions** — optional `(entity, match_state)` AND-list; rule arms only when all conditions match
- **Cooldown / debounce** — per-entity cooldown after enforcement to avoid loop fights
- **Rate limiting** — per-rule cap on enforcements per minute; exceeding it auto-suppresses the rule
- **Suppression** — temporary pause via service call or card button; permanent disable via the `enabled` switch
- **Logbook integration** — every enforcement is logged
- **Custom Lovelace card** — color-coded status badge, a live-ticking idle-reason line (cooldown / suppression countdown), a per-target "needs attention" panel, enforcement counters, bound entity compliance, and quick-action buttons

## Card

Add to any dashboard:

```yaml
type: custom:entity-guard-card
rule_id: <config_entry_id>
```

The card auto-registers when the integration loads. No manual resource configuration needed.

![Entity Guard card](https://raw.githubusercontent.com/italo-lombardi/Home-Assistant-EntityGuard/main/assets/10_card_idle.png)

## Setup

1. Install via HACS (custom repository: `italo-lombardi/Home-Assistant-EntityGuard`)
2. **Settings → Devices & Services → Add Integration → Entity Guard**
3. Follow the config flow to create your first rule
