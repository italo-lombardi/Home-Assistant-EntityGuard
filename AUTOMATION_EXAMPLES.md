# Entity Guard — Automation Examples

Two ways to react to rule events:

1. **Trigger picker (recommended, HA 2026.7.0+)** — pick events straight from the automation editor, no YAML, no `rule_id` lookup. See below.
2. **Event triggers (`platform: event`)** — works on every HA version; filter by `rule_id` by hand. Used by every example from [Notifications](#notifications) down.

Event examples use `rule_id` (the stable rule ID) rather than `rule_name` so renames don't break automations.  
To find a rule's ID: enable `sensor.<rule>_rule_id` in the entity registry — its state is the ID to copy.

---

## Trigger picker (Home Assistant 2026.7.0+)

> **Newer HA only.** The trigger picker needs **Home Assistant 2026.7.0+**. On older cores, use the event-based examples further down (`platform: event`) — they work on every version.

Entity Guard registers all seven rule events as native triggers, pickable straight from the automation editor (Settings → Automations → Add trigger → Entity Guard) — no hand-typed YAML, no `rule_id` lookup. Each trigger has an optional **Rule** field: pick one rule, or leave it empty to fire for **any** rule.

![Trigger picker](assets/16_trigger_picker.png)

### Notify on any rule event (any-rule)

```yaml
automation:
  alias: Entity Guard — notify on any rule event
  triggers:
    - trigger: entity_guard.enforced
    - trigger: entity_guard.skipped
    - trigger: entity_guard.loop_detected
    - trigger: entity_guard.suppressed
    - trigger: entity_guard.verified
    - trigger: entity_guard.unreachable
    - trigger: entity_guard.cancelled
  actions:
    - action: notify.notify
      data:
        title: "Entity Guard: {{ trigger.event_type }}"
        message: >-
          {{ trigger.event_data.rule_name | default('(unknown rule)') }} —
          {{ trigger.event_data.target_entity_id | default(trigger.event_data.entity_id) }}
  mode: queued
  max: 25
```

### Scope a trigger to one rule

Add `config_entry_id` (the rule's config entry id) to any trigger:

```yaml
  triggers:
    - trigger: entity_guard.unreachable
      config_entry_id: 01abc...   # this rule only
```

Trigger template variables: `trigger.event_type` (the full event name, e.g. `entity_guard_enforced`), `trigger.rule_id`, `trigger.rule_name`, `trigger.entity_id` (the payload's `entity_id`), `trigger.event_data` (full event payload — fields in the [reference](#event-payload-reference) at the bottom).

---

## Notifications

### Notify when a specific rule enforces

```yaml
automation:
  alias: Notify — balcony light enforced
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

### Notify when any rule enforces (all rules)

```yaml
automation:
  alias: Notify — any Entity Guard enforcement
  trigger:
    - platform: event
      event_type: entity_guard_enforced
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: >
          [Entity Guard] {{ trigger.event.data.rule_name }}
          enforced {{ trigger.event.data.target_entity_id }}
```

### Notify when a rule enters error state

Fires after 3 consecutive failed service calls (the call raised or timed out). The status stays `error` until one successful Entity Guard enforcement or **Clear history (counters)** — it survives disable/enable, master off/on and restart. See [Behavior reference §10](BEHAVIOR_REFERENCE.md#10-debounce-cooldown-and-sticky-error).

```yaml
automation:
  alias: Notify — rule error
  trigger:
    - platform: state
      entity_id: sensor.balcony_light_off_status
      to: error
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: >
          Entity Guard rule "{{ state_attr('sensor.balcony_light_off_status', 'friendly_name') }}"
          is in ERROR state. See the status sensor's last_error attribute.
```

### Notify when loop protection fires

```yaml
automation:
  alias: Notify — loop detected
  trigger:
    - platform: event
      event_type: entity_guard_loop_detected
  action:
    - service: notify.mobile_app_my_phone
      data:
        title: "Entity Guard loop detected"
        message: >
          Rule "{{ trigger.event.data.rule_name }}" tripped loop protection
          ({{ trigger.event.data.cause }}) on {{ trigger.event.data.entity_id }}.
          Rule auto-suppressed until {{ as_timestamp(trigger.event.data.suppressed_until) | timestamp_custom('%H:%M') }}.
```

---

## Rule control

### Disable a rule during a scheduled window (e.g. guests overnight)

```yaml
automation:
  - alias: EG — disable kids TV rule at night
    trigger:
      - platform: time
        at: "22:00:00"
    action:
      - service: switch.turn_off
        target:
          entity_id: switch.kids_tv_off_rule_enabled

  - alias: EG — re-enable kids TV rule in the morning
    trigger:
      - platform: time
        at: "07:00:00"
    action:
      - service: switch.turn_on
        target:
          entity_id: switch.kids_tv_off_rule_enabled
```

### Enforce once — disable rule after first enforcement

Useful when you want a rule to fire exactly once (e.g. turn off the balcony light after occupancy clears for the first time) and stay dormant until you re-arm it manually.

Trigger on the `entity_guard_enforced` event and turn off the rule's enabled switch. The rule stays disabled until you flip the switch back on — either manually or via another automation.

```yaml
automation:
  alias: EG — balcony light rule fires once
  trigger:
    - platform: event
      event_type: entity_guard_enforced
      event_data:
        rule_id: "54a6b7be-5da0-43cc-b7f1-2cc5ec03e98e"   # replace with your rule_id
  action:
    - service: switch.turn_off
      target:
        entity_id: switch.balcony_light_off_enabled
```

To re-arm automatically the next morning (so it fires once per day):

```yaml
automation:
  alias: EG — re-arm balcony rule at sunrise
  trigger:
    - platform: sun
      event: sunrise
  action:
    - service: switch.turn_on
      target:
        entity_id: switch.balcony_light_off_enabled
```

To re-arm when occupancy returns (so it fires once per occupancy session):

```yaml
automation:
  alias: EG — re-arm balcony rule when occupied
  trigger:
    - platform: state
      entity_id: binary_sensor.balcony_occupancy
      to: "on"
  action:
    - service: switch.turn_on
      target:
        entity_id: switch.balcony_light_off_enabled
```

> **Tip:** The rule switch entity id follows the pattern `switch.<rule_name_slug>_enabled`. If unsure, find it in **Settings → Devices & Services → Entity Guard → your rule**.

### Suppress a rule when someone arrives home

```yaml
automation:
  alias: EG — suppress diffuser rule when Alice arrives
  trigger:
    - platform: state
      entity_id: person.alice
      to: home
  action:
    - service: entity_guard.suppress
      data:
        rule_id: "54a6b7be-5da0-43cc-b7f1-2cc5ec03e98e"   # rule UUID (sensor.<rule>_rule_id) or rule name
        duration_minutes: 60
```

### Unsuppress a rule manually via automation

```yaml
automation:
  alias: EG — unsuppress diffuser rule when Alice leaves
  trigger:
    - platform: state
      entity_id: person.alice
      from: home
  action:
    - service: entity_guard.unsuppress
      data:
        rule_id: "54a6b7be-5da0-43cc-b7f1-2cc5ec03e98e"   # rule UUID (sensor.<rule>_rule_id) or rule name
```

### Disable all rules temporarily (panic stop)

```yaml
automation:
  alias: EG — panic stop via input button
  trigger:
    - platform: state
      entity_id: input_button.emergency_stop
  action:
    - service: entity_guard.panic_stop
```

---

## Reacting to enforcement

### Trigger on recently_enforced sensor (simple binary trigger)

`binary_sensor.<rule>_recently_enforced` stays ON for 30 seconds after enforcement; pulses off→on on repeated enforcements so each one re-triggers.

The sensor exposes these attributes — no need for a separate event listener:

| Attribute | Example value |
|-----------|---------------|
| `rule_name` | `"Balcony Light OFF"` |
| `target_entities` | `["light.balcony_light"]` |
| `target_entity_names` | `["Balcony Light"]` |
| `target` | `"off"` (state mode) or `64` (attribute mode) |
| `delay_seconds` | `0` |

```yaml
automation:
  alias: React to balcony rule enforcement
  trigger:
    - platform: state
      entity_id: binary_sensor.balcony_light_off_recently_enforced
      to: "on"
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: >
          {{ state_attr('binary_sensor.balcony_light_off_recently_enforced', 'rule_name') }}
          enforced {{ state_attr('binary_sensor.balcony_light_off_recently_enforced', 'target_entities') | join(', ') }}
          → {{ state_attr('binary_sensor.balcony_light_off_recently_enforced', 'target') }}
```

To handle **any rule** with a single automation, listen to the event instead (see [Notify when any rule enforces](#notify-when-any-rule-enforces-all-rules)).

### Flash a light when any rule enforces

```yaml
automation:
  alias: EG — flash indicator light on enforcement
  trigger:
    - platform: event
      event_type: entity_guard_enforced
  action:
    - service: light.turn_on
      target:
        entity_id: light.hallway_indicator
      data:
        flash: short
```

### Log all enforcements to a persistent notification

```yaml
automation:
  alias: EG — log enforcements to persistent notification
  trigger:
    - platform: event
      event_type: entity_guard_enforced
  action:
    - service: persistent_notification.create
      data:
        notification_id: "eg_enforcement_log"
        title: "Entity Guard — last enforcement"
        message: >
          {{ now().strftime('%H:%M:%S') }}
          {{ trigger.event.data.rule_name }}
          → {{ trigger.event.data.target_entity_id }} set to {{ trigger.event.data.target }}
```

### Increment a counter on every enforcement (for dashboards)

```yaml
# configuration.yaml
counter:
  entity_guard_total:
    name: "Entity Guard enforcements"
    initial: 0
    step: 1

# automation
automation:
  alias: EG — increment enforcement counter
  trigger:
    - platform: event
      event_type: entity_guard_enforced
  action:
    - service: counter.increment
      target:
        entity_id: counter.entity_guard_total
```

---

## Conditional rules via automations

### Enable a rule only when night mode is active

```yaml
automation:
  alias: EG — enable brightness cap at night
  trigger:
    - platform: state
      entity_id: input_boolean.night_mode
  action:
    - choose:
        - conditions:
            - condition: state
              entity_id: input_boolean.night_mode
              state: "on"
          sequence:
            - service: switch.turn_on
              target:
                entity_id: switch.bedroom_brightness_cap_enabled
      default:
        - service: switch.turn_off
          target:
            entity_id: switch.bedroom_brightness_cap_enabled
```

> **Tip:** For condition-based activation, prefer the rule's own **Conditions** (a.k.a. flags) instead — they are evaluated atomically and don't require a separate automation. Use the above pattern only when the condition involves complex logic that conditions cannot express.

---

## Telling manual force from automatic enforcement

Every Entity Guard event carries a boolean **`forced`** field: `true` when the action came from a manual test-enforce (the rule card's **Test enforce** button or `button.press` on `button.<rule>_test_enforce`), `false` when it came from an automatic trigger. Gate on it to react only to real automatic enforcements — or only to your own manual tests.

### Notify only on automatic enforcement (ignore manual tests)

```yaml
automation:
  alias: EG — notify on automatic enforcement only
  trigger:
    - platform: event
      event_type: entity_guard_enforced
  condition:
    - condition: template
      value_template: "{{ not trigger.event.data.forced }}"
  action:
    - service: notify.mobile_app_my_phone
      data:
        message: >
          [auto] {{ trigger.event.data.rule_name }}
          enforced {{ trigger.event.data.target_entity_id }}
```

### Confirm a manual test actually verified

Pair `forced` with the verify events: fire a confirmation only when a button-press enforcement is later verified as reaching its target.

```yaml
automation:
  alias: EG — confirm manual test verified
  trigger:
    - platform: event
      event_type: entity_guard_enforced_verified
      event_data:
        forced: true
  action:
    - service: notify.mobile_app_my_phone
      data:
        title: "Entity Guard test passed"
        message: >
          Manual test of {{ trigger.event.data.rule_name }} verified
          {{ trigger.event.data.target_entity_id }}.
```

> `forced` is present on all seven events — `enforced`, `verified`, `unreachable`, `cancelled`, `skipped`, `loop_detected`, `suppressed`. On `loop_detected` and `suppressed` it is always `false` (neither is an enforce action).

---

## Event payload reference

All `entity_guard_enforced` event fields:

| Field | Example | Notes |
|-------|---------|-------|
| `rule_id` | `54a6b7be-5da0-43cc-b7f1-2cc5ec03e98e` | Stable rule ID (the value of `sensor.<rule>_rule_id`). Use this for filtering. |
| `rule_name` | `Balcony Light OFF` | Display name — can change if rule is renamed |
| `entity_id` | `sensor.balcony_light_off_status` | The rule's own status sensor (not the target) |
| `target_entity_id` | `light.balcony_light` | The entity that was enforced |
| `domain` | `light` | Domain of the enforced entity |
| `trigger` | `fixed_state` | The rule mode: `fixed_state`, `fixed_attribute`, `dynamic_state` or `dynamic_attribute` |
| `target` | `off` | Target state or attribute value that was set |
| `reason` | `rule_match` | Always `rule_match` for normal enforcement |
| `user_id` | `abc123` or `null` | The user who pressed **Test enforce** (also on that forced run's corrective retries); `null` for automatic enforcement |
| `forced` | `false` | `true` = manual test-enforce (card button or `button.<rule>_test_enforce`); `false` = automatic trigger. On every event. |

Other events share `rule_id`, `rule_name`, `entity_id` and `forced`:

| Event | `entity_id` is | Extra fields |
|-------|----------------|--------------|
| `entity_guard_enforced_verified` | the rule's status sensor | `target_entity_id`, `domain`, `trigger`, `target`, `attempts` |
| `entity_guard_enforced_unreachable` | the rule's status sensor | `target_entity_id`, `domain`, `trigger`, `target`, `reason` (`unreachable_after_retries`), `attempts` |
| `entity_guard_enforced_cancelled` | the rule's status sensor | `target_entity_id`, `domain`, `trigger`, `target`, `reason` (one of six — see [Behavior reference §4](BEHAVIOR_REFERENCE.md#4-cancelled--the-six-reasons)) |
| `entity_guard_skipped` | the target | `reason`; `error` (exception text, on `service_call_failed` / `member_unavailable`); `members` (on `member_unavailable`) |
| `entity_guard_loop_detected` | the target | `suppressed_until`, `limit`, `cause` (`rate_limit` / `unreachable_loop`) |
| `entity_guard_suppressed` | the rule's status sensor | `suppressed_until`, `user_id` |
