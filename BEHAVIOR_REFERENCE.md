# Entity Guard — Behavior Reference

How the rule engine decides, acts, verifies, and signals. This is the runtime
truth behind the events in the trigger picker and the status shown on the card.
For ready-made automations that consume these events see
[`AUTOMATION_EXAMPLES.md`](AUTOMATION_EXAMPLES.md).

Source of truth: `custom_components/entity_guard/rule_engine.py`. Event names:
`const.py` (the `EVENT_*` constants).

---

## 1. What a rule does

A rule watches its target entities and drives them to a desired state when they
drift. The desired state comes from the rule's **mode**:

- **Fixed state** (`fixed_state`) — hold a state you pick (e.g. "this switch must stay `on`").
- **Fixed attribute** (`fixed_attribute`) — clamp a numeric attribute or match a color you pick.
- **Dynamic state (Follow mode)** (`dynamic_state`) — the target's on/off follows a source entity, mirrored or inverted.
- **Dynamic attribute (Follow mode)** (`dynamic_attribute`) — a target attribute follows a value read live from a source entity (its state or one of its attributes).

Attribute rules (fixed or dynamic) only accept attributes a target's domain can set: light → brightness / rgb_color / color_temp_kelvin, media_player → volume_level, climate / water_heater → temperature, fan → percentage. Other target domains are state-only.

When the target drifts from desired, the rule **enforces** (sends the matching
service call). Everything below is what happens around that single act.

---

## 2. The seven events

All payloads carry `rule_id`, `rule_name`, `entity_id`, and `forced` — `true`
when the enforce came from a manual force (the rule's **Test enforce** button),
`false` for an automatic trigger. `entity_id` is the rule's status sensor on
**enforced**, **verified**, **unreachable**, **cancelled**, and **suppressed**;
on **skipped** and **loop_detected** it is instead the target entity the skip or
loop is about. **enforced**, **verified**, **unreachable** and **cancelled**
name the target in `target_entity_id`, and carry the rule mode in `trigger`.
The verify family (`verified` / `unreachable` / `cancelled`)
fires **only when verify is enabled on the rule**.

| Event | Fires when | Example | Outcome |
|---|---|---|---|
| **enforced** | Rule acts: commands target to desired (service call sent and returned without error). Fires *after* the call, not when sent. It does not confirm that the command was actually executed (async ACK ≠ state change). If verify is on and the target doesn't obey, Entity Guard tries the command again (a "corrective"). Each successful retry fires `enforced` again, but the "Enforcements" count only goes up once. | Rule "lamp on"; lamp turns off → `light.turn_on`. | `entity_guard_enforced`. Lamp commanded on (but not confirmed that turned on). |
| **skipped** (overview) | Rule decided not to act, or tried and failed. Reasons split out in the rows below. Many not-triggered cases — source offline when the trigger is evaluated, below threshold, already compliant, a cooldown hit, unmet conditions — fire *nothing* at all and are not counted. | Follow rule; source sensor `unavailable`. | `entity_guard_skipped` (`reason` names which of the 11 below). No write. |
| **skipped** · `source_is_target` | target entity is also the source — never enforce the source onto itself | Follow rule where the picked target is the same entity as the source. | `entity_guard_skipped` (`source_is_target`). No write. |
| **skipped** · `light_unavailable` | color rule only — target light is `unavailable`/`unknown`, so its color can't be set; a fixed-state rule hitting an unavailable target doesn't use this reason, it's one of the silent not-triggered cases that fire nothing | Color rule holds a bulb at red; the bulb drops to `unavailable`. | `entity_guard_skipped` (`light_unavailable`). No write. |
| **skipped** · `light_off` | any attribute rule (fixed or Follow, numeric or color) — target light is off; the rule waits for the light to be on instead of turning it on. A **Test enforce** press does not skip: it sends the command and switches the light on. | Color rule holds a bulb at red; the bulb is switched off. | `entity_guard_skipped` (`light_off`). No write. |
| **skipped** · `target_off` | any attribute rule (fixed or Follow) on a fan, media player, climate or water heater — the target is off (fan not `on`, media player `off` / `standby`, climate or water heater `off`); the rule waits for it to be on instead of turning it on. A **Test enforce** press does not skip: it sends the command (a fan switches on; a climate, water heater or media player gets the value but may stay off). | Fan speed rule holds a fan at 50 %; the fan is switched off. | `entity_guard_skipped` (`target_off`). No write. |
| **skipped** · `attribute_unavailable` | color rule with a fixed target only — the target light is on but its color attribute (`rgb_color` / `color_temp_kelvin`) is missing or unreadable, so it can't be compared | Color rule holds a bulb at 2700 K; the bulb is on in a mode that reports no `color_temp_kelvin`. | `entity_guard_skipped` (`attribute_unavailable`). No write. |
| **skipped** · `source_offline` | follow (dynamic_state) rule only. At enforce time the engine re-reads the source and finds it offline/unknown, so it can't tell what on/off to copy — skips instead of guessing. No service call sent. | Follow-state rule; the source sensor goes `unavailable` between trigger and enforce. | `entity_guard_skipped` (`source_offline`). No write. |
| **skipped** · `source_value_unavailable` | follow (dynamic_attribute) rule only. Twin of `source_offline` but for an attribute mirror: at enforce time the engine re-reads the source value and gets nothing — either the source is offline, or the specific attribute it copies is missing. Won't write an empty value — skips. No service call sent. | Follow-brightness rule; the source's `brightness` attribute is missing at enforce. | `entity_guard_skipped` (`source_value_unavailable`). No write. |
| **skipped** · `no_service_mapping` | the engine couldn't find which Home Assistant service to call for this target and desired state. Two shapes: the target's **domain** has no mapping at all (Entity Guard can't drive it), or the domain IS mapped but this specific **state** has none — a non-on/off state with no recipe, or a mode state the device won't accept (e.g. `climate` → `banana`). An attribute rule also lands here when its target is outside the attribute's domain (a fan in a brightness rule, a legacy `group.*`); a `water_heater` in a temperature rule is driven with `water_heater.set_temperature`. No service call sent. | Rule targets a domain Entity Guard has no recipe for; or a `climate` rule asks for an hvac mode the device doesn't list. | `entity_guard_skipped` (`no_service_mapping`). No write. Raises a repair issue — a domain card when the whole domain is unsupported, a state card when only the state is. The card clears whenever the rule is edited or deleted, unless another rule still raises it; a rule that is still unsupported raises it again on its next enforce. A domain card is raised only when the domain has no mapping at all (e.g. a legacy `group.*` in an attribute rule): an attribute rule aimed at a domain Entity Guard does map (a fan in a brightness rule) only skips. |
| **skipped** · `member_unavailable` | the target is a group, and the group as a whole already reached the desired state, but one dead member in it raised an error when commanded. Entity Guard treats that as a harmless skip (the group is correct) instead of a failure — it does not climb toward the red error banner. The dead members (capped, with a "+N more" tail past three) ride the event payload and show on the rule's status card. | Light group commanded off; one bulb is offline and raises, but the group already reads off. | `entity_guard_skipped` (`member_unavailable`, `members`). No error climb. |
| **skipped** · `service_call_failed` | the command was sent but the service raised an error or timed out. Unlike the others, this is a genuine failure: it carries the error, counts toward the error threshold, and enough in a row turns the rule's card red. Recorded with outcome "failed" — so is `unreachable_after_retries` below; every other reason records "skipped". Neither of the two counts toward the skip counters. | Switch rule enforces on; the integration throws on the `turn_on` call. | `entity_guard_skipped` (`service_call_failed`, `error`). Outcome "failed"; climbs toward red banner. |
| **skipped** · `unreachable_after_retries` | verify only. The target was re-commanded up to `VERIFY_MAX_ATTEMPTS` (2) correctives and never reached the desired state, with no error raised — silent non-compliance (a device that acknowledges the command but doesn't move). Fires alongside the `unreachable` event, and is throttled to once per dead-device streak so it doesn't flood. | Dead bulb commanded on, then re-commanded 2× (VERIFY_MAX_ATTEMPTS), still off. | `entity_guard_skipped` (`unreachable_after_retries`). Also fires `unreachable`. Outcome "failed"; not counted in the skip counters. |
| **loop_detected** · `rate_limit` | Counted enforces in a 60s window exceed `max_enforcements_per_minute` → rule self-suppresses. Counted = real triggers + self-heal re-enters; the verify cycle's own correctives and manual Force presses are not counted (a Force still adds to the Enforcements counters). | Light flaps 11×/min, limit 10. | Fires `entity_guard_loop_detected`; payload `cause="rate_limit"`, plus `suppressed_until` and `limit` (the `max_enforcements_per_minute` it breached). Rule auto-suppressed 15 min. Also raises a persistent notification "Entity Guard loop detected" (one per rule, replaced on a repeat trip, stays until dismissed or Home Assistant restarts). |
| **loop_detected** · `unreachable_loop` | Dead-device kill-switch (**verify only**): a verify target never reached desired after `CONSECUTIVE_EXHAUSTION_LIMIT` (5) self-heal cycles. Backstop for when the rate limit is high or off — a low `max_enforcements_per_minute` trips `rate_limit` first (whichever threshold is lower wins). | Verify rule on a dead bulb exhausts 5 full self-heal cycles. | Fires `entity_guard_loop_detected`; payload `cause="unreachable_loop"`, plus `suppressed_until` and `limit`. Note `limit` is still `max_enforcements_per_minute`, not what tripped this path (the 5-cycle `CONSECUTIVE_EXHAUSTION_LIMIT`). Rule auto-suppressed 15 min. Also raises a persistent notification "Entity Guard loop detected" (one per rule, replaced on a repeat trip, stays until dismissed or Home Assistant restarts). |
| **suppressed** | Manual pause: `entity_guard.suppress` (service or the card's Suppress button), duration 1–1440 min (max 24h); also fired once per rule by `entity_guard.panic_stop` (60 min, §12). Automatic suppression never fires this — it fires `loop_detected`. For longer, disable the rule's switch (indefinite, no auto-resume). | `suppress` for 480 min (8h) overnight. | Fires `entity_guard_suppressed`; payload `suppressed_until` + `user_id`. Rule paused (all targets, pending enforces cancelled) until then. |
| **verified** | Verify-on + target re-read **reached desired**. State-based (doesn't care who moved it). One pulse at confirm. `attempts` = commands this cycle sent: 1 = the original command only, N+1 = after N correctives. It is a true count even for a chatty device (attribute updates reset the internal retry budget, §8, but never this count). A corrective whose own acknowledgement reaches desired confirms immediately (no extra ~5 s wait). | Force switch off → engine enforces on → re-read sees on. | `entity_guard_enforced_verified` (attempts). Confirmed success. |
| **unreachable** | Verify-on + target **never reached desired** after `VERIFY_MAX_ATTEMPTS` (2) correctives, service call did NOT raise (silent non-compliance). Fires on the first failure, then stays quiet until the target reports any state event (§8), so repeated failures don't spam the event. | Dead bulb commanded on, re-commanded 2×, still off. | `entity_guard_enforced_unreachable` (reason `unreachable_after_retries`, `attempts` = commands sent, normally 3). Also fires `skipped` (`unreachable_after_retries`). |
| **cancelled** | Verify-on + an armed verify cycle **abandoned mid-window before any verdict** — an external condition changed (the rule was disabled, master went off, it was suppressed, or its conditions lapsed), or the cycle can no longer be judged (the target went `unavailable`/`unknown`/missing, or a follow rule's source went offline). Not a success; no verdict was reached and no corrective is sent. Fires once at the drop. A further reason, `unloaded` (on teardown), drops silently. | Rule disabled, or the hub master switched off, while a verify cycle is armed; a `suppress` call lands mid-window; a condition the rule depends on (e.g. "only while Home") flips to false before the re-read confirms; the bulb drops off Zigbee 2 s after the command. | `entity_guard_enforced_cancelled` (reason). |

> **Gate automations on `verified`, not `enforced`.** Under verify, `enforced`
> is provisional — the command was sent but not yet confirmed landed.

> **Groups.** A group target (for example a light group) is judged on the group's own state, which follows the group's own definition: an any-on group reads on when one member is on, an all-on group only when every member is. Entity Guard does not override it. A write to a group is sent to the group, so it reaches every member, including members that were off.

---

## 3. The verify lifecycle

When verify is enabled, a successful enforce **arms a verify cycle** instead of
ending there. The cycle resolves exactly one way:

```
enforce (verify on)
   │
   ├─ target reaches desired ──────────────► VERIFIED        (success)
   │
   ├─ VERIFY_MAX_ATTEMPTS (2) correctives, still not reached ──► UNREACHABLE (silent fail)
   │
   └─ rule/hub off, suppressed, conditions lapsed, or target/source offline ──► CANCELLED   (no verdict)
```

**Confirmed fast or slow, same verdict.** A cycle confirms the instant the
target reports it reached desired (for a slow command, the instant the command returns — see below), or at a short fallback deadline (~5 s) if no
report arrives first. A fast device confirms immediately; a slow one confirms at
the deadline. Either way the verdict is the same — timing changes only how long
it takes, never the outcome. Manual force is no different: a forced run verifies
for real (it only skips the rule's conditions and suppression), confirming the same two ways.
A target still moving (cover closing, vacuum returning, …) waits past the deadline, up to its transit cap (§4).

**Example — manual force on a "waiting on conditions" rule (verify on).**
A manual force bypasses the rule's conditions, so the cycle runs to a real
verdict instead of dropping `cancelled(flags_unmet)`. Shown below as
`status sensor` (raw key) → `card badge` (friendly label).

*Fast target* — obeys in-tick, verify confirms same-tick, no `verifying`:

| step | status sensor | card badge |
|---|---|---|
| before press | `conditional` | Waiting on conditions |
| force fires enforce | `enforcing` | Enforcing |
| device obeys in-tick, verify confirms same tick | — | — |
| done, conditions still unmet | `conditional` | Waiting on conditions |

*Slow target* — same press, parks at `verifying` for the deadline (~5 s):

| step | status sensor | card badge |
|---|---|---|
| before press | `conditional` | Waiting on conditions |
| force fires enforce | `enforcing` | Enforcing |
| no in-tick ACK → verify parks | `verifying` | Verifying |
| ~5 s: state event lands reached → `verified` | — | — |
| done, conditions still unmet | `conditional` | Waiting on conditions |

Same outcome (`VERIFIED`); the only difference is whether `verifying` is
visible — it parks **only** when a target doesn't confirm in-tick.

*Slow command* — the device reports desired while Entity Guard's service call is still running (e.g. a light group whose call waits on slow cloud or Bluetooth members):

| step | status sensor | card badge |
|---|---|---|
| before press | `conditional` | Waiting on conditions |
| force fires enforce, call in flight | `enforcing` | Enforcing |
| device reports desired mid-call | `enforcing` | Enforcing |
| call returns: `enforced`, then `verified` | — | — |
| done, conditions still unmet | `conditional` | Waiting on conditions |

**Verify never starts before the enforce is reported.** While the command is in flight the status stays `enforcing` — never `conditional` or `verifying`, also for a forced run on a rule whose conditions are unmet. A target that reports desired during the call is remembered. When the call returns, `enforced` fires first and the cycle is judged at once: the drop reasons (§4) on the live state first, then `verified` (attempts 1) if the target reached desired during the call or reads it now. A change in between (e.g. an automation switching the light back on) does not reopen the cycle and gets no corrective. If the target reported nothing, the cycle parks at `verifying` and the ~5 s deadline starts when the call returns. A call that fails or times out fires only `skipped`; no cycle arms.

**Turning verify on or off reloads the rule.** You change it in the rule's
options or with its **Verify enforcement worked** switch
(`switch.<rule>_verify_enforcement_worked`, state-mode rules only). Either way
the rule reloads, which restarts its startup grace (§10). Turning verify back
**on** after it was turned off causes one extra reload about 30 s later: Home
Assistant schedules it because Entity Guard re-enables the rule's three
`recently_enforced_*` verify sensors, which were disabled when verify went off.
That reload restarts the grace again, so the rule does not act until the second
grace ends.

---

## 4. `cancelled` — the six reasons

Checked in this fixed order — `unloaded` → `disabled` → `master_off` → `suppressed` → `flags_unmet` → `target_offline` → `source_offline` — and the first match wins, so exactly one `cancelled` fires with the highest-ranked reason (e.g. a suppressed rule whose target then drops offline reports `suppressed`). A forced cycle skips `suppressed` and `flags_unmet`, so for a forced cycle an offline target reports `target_offline`. All reasons are checked before the reached-check (a target that already reached desired is still dropped if a reason trips):

| Order | reason | Condition | Fires event? | Bypassed by force? |
|---|---|---|---|---|
| 0 | `unloaded` | integration tearing down | **No** — silent | No |
| 1 | `disabled` | rule's own switch off during window | Yes | **No** — drops even forced (can't re-enable an off rule); a Test enforce started while the rule was already off is not dropped for it (§5) |
| 2 | `master_off` | hub master switch off during window | Yes | **No** — same |
| 3 | `suppressed` | suppression active during window | Yes | **Yes** — force skips it |
| 4 | `flags_unmet` | the rule's conditions lapsed mid-window | Yes | **Yes** — force skips it |
| 5 | `target_offline` | the target is `unavailable`, `unknown` or missing when the cycle is judged | Yes | **No** — an offline device can't be judged, forced or not |
| 6 | `source_offline` | follow (dynamic_state) rule whose source is offline / its attribute missing, so the desired state is undeterminable | Yes | **No** — same |

`unloaded` is checked first but fires **no** `cancelled` event (the entry is going away), so there are **six visible reasons, not seven**.

**Offline never counts as "not reached".** An offline target or source ends the cycle as `cancelled`; Entity Guard sends no corrective and never fires `verified` or `unreachable` for it. A target that drops offline mid-window is reported immediately (its own state event). A follow source that drops offline is reported at the next judgement point (the ~5 s deadline, or sooner if the target reports a state). A light **group** is judged on the group's own state: one dead member does not make the group offline.

**Still moving = wait.** Under verify, a target in a transit state — `cover` / `valve` `opening` / `closing`, `lock` `locking` / `unlocking`, `vacuum` / `lawn_mower` `returning` — is neither reached nor a reason to retry. The cycle stays open (`verifying`), sends no corrective and counts no attempt, and resolves when the target reports its end state: `verified` if that is the desired state, otherwise the normal corrective path. The wait is capped: 120 s for cover, valve and lock, 600 s for vacuum and lawn_mower, measured from the cycle's arm (after the command returns) and not restarted by its correctives. A target still in transit past the cap counts as stuck: normal correctives run, and the cycle can end `unreachable`. The drop reasons above still apply mid-move (e.g. disabling the rule while a cover is closing fires `cancelled(disabled)`). A fixed-state rule whose desired state is itself a transit state (e.g. a vacuum held at `returning`) is not waiting: that state is reached. Outside the verify cycle, Follow (dynamic_state) rules also hold a target that is moving **toward** the desired state, verify on or off: a cover or valve `opening` or a lock `unlocking` while the source asks for on, or a cover/valve `closing`, a lock `locking` or a vacuum/lawn mower `returning` while it asks for off, is not re-commanded on its state or attribute updates (so a garage door reporting its position while it opens no longer trips loop protection). This hold uses the same cap, measured from when the target entered the moving state (attribute-only updates don't restart it); past the cap a stuck mover counts as never reached in either direction and is re-commanded once per transit episode and direction (a source flip is a new demand) (also a `closing` / `locking` / `returning` target while the source asks for off); a state change starts a new episode, attribute-only updates do not, and a send that fails still counts as that episode's send, so a healthy slow mover reporting its position isn't suppressed by loop protection. With verify on, the verify cycle still runs its own bounded correctives. With verify off, the cap is only checked when the target reports a state or attribute update: a mover that is stuck and goes silent is not re-evaluated until its next update (with verify on, the verify deadline covers it). A target moving **away** from the desired state is enforced, also once per transit episode and direction (a gate that keeps `opening` under a local override while the source asks for closed gets one `close_cover`, not one per position update). Fixed-state rules get no such hold outside verify: a transit state triggers them only if it is one of the rule's trigger states.

**reached-but-dropped.** A target that physically reached desired still resolves
`CANCELLED` if a reason tripped mid-window (e.g. conditions lapse + reached →
`cancelled(flags_unmet)`, not `verified`). The device being correct does not
save the cycle.

---

## 5. Forced cycles (manual **Test enforce**)

A manual force (the rule's **Test enforce** button, `button.<rule>_test_enforce`, pressed from the card or via `button.press`) runs the rule
against every target immediately, overriding the conditions. A forced cycle
**judges the device only**:

- it skips the `suppressed` and `flags_unmet` drops — so if verify is on, the
  cycle still runs and resolves to a real `VERIFIED` or `UNREACHABLE` instead of
  dropping `cancelled`;
- it **sends even to an off target**: an attribute rule's `light_off` / `target_off` skip applies to automatic enforcement only; a forced press sends the command anyway (a light or fan switches on).
- it **still acts** on a rule that is disabled or whose hub master is off (deliberate: test a rule before enabling it). The command is sent once and `enforced` fires with `forced: true`; the status shows `enforcing` for the call. With verify on, the device is then judged once: `verifying` until it reports desired (`verified`), or at the first check `unreachable` (`attempts` 1). No corrective and no self-heal run, because the rule is off. Then the status returns to `disabled` / `master_disabled`.
- turning the hub master off (or `panic_stop`) **during** a multi-target force stops it: the target being commanded finishes, and the remaining targets are not commanded.
- a verify cycle already in flight is still dropped as `cancelled` (`disabled`, `master_off`, `target_offline`, `source_offline`) when the rule or hub is switched off, or the device or source goes offline. This applies during a corrective retry too.

A force only verifies if the rule has **verify enabled** (and is a state-mode
rule). Force overrides the conditions, not the verify setting — on a verify-off
rule the force just enforces once and stops, with no `verifying` step and no
verdict.

Once a forced cycle self-heals into an automatic re-enforce, it **drops the
forced status** so the re-enter no longer bypasses anything. While the rule is suppressed or inside startup grace, no self-heal is armed: the suppression-end or grace-end re-check judges the target instead.

**Pressing Test enforce while an automatic verify is running replaces it.** The automatic cycle ends silently (no `verified`, `unreachable` or `cancelled` for it) and a fresh forced cycle starts with a full retry budget and `attempts` counted from 1. Only the forced cycle's verdict is reported. If the forced command itself fails, the only event is `skipped` (`service_call_failed`, `forced: true`): the replaced automatic cycle reports nothing, and no forced cycle arms.

A forced run fires the same events as an automatic one (`enforced`, `skipped`, and when verify is on, `verified` / `unreachable` / `cancelled`), each carrying `forced: true` so an automation can tell a manual test run from a real trigger and act only on one. This includes the verify cycle's **corrective** re-enforces: their `enforced` / `skipped` events carry `forced: true` too. Correctives inside a forced cycle keep the force's suppression and conditions bypass (a forced cycle is not dropped as `suppressed` or `flags_unmet`, §4), but not its disabled / master-off bypass: switching the rule or the master off mid-cycle drops it as `cancelled`. The **self-heal** re-enforce after the cycle exhausts is an automatic enforce and carries `forced: false`.

**Who pressed.** The press's own `enforced` event carries the presser's `user_id`, also recorded as `last_triggered_by` on the status sensor. The forced cycle's correctives carry the same `user_id`, so `last_triggered_by` stays the presser's. Correctives of an automatic cycle, and the self-heal re-enforce, carry `user_id: null` — Entity Guard acted.

---

## 6. Suppression

`entity_guard.suppress` pauses a rule for a set duration (1–1440 minutes, max
24 h). It is **rule-scoped** — it covers all of the rule's target entities at
once and cancels any in-flight pending enforcements, so a rule about to fire is
stopped. The `suppressed` event's `entity_id` is the rule's own status sensor
(suppression isn't tied to one target), the unambiguous id for logbook and
trigger filters.

Suppression catches a rule at any point in its act-and-verify cycle, with one
exception — a command already on the wire:

| Rule state when suppressed | Stopped? | What happens |
|---|---|---|
| About to enforce (delay countdown) | **Yes** | the pending enforce is cancelled before it fires |
| Enforcing (command in flight) | **No** | a command already sent runs to completion — suppression can't recall it |
| About to verify (command sent, verify arming) | **Yes** | the verify arms but never confirms — it resolves `cancelled`, not `verified` |
| Verifying (verify cycle armed) | **Yes** | the cycle ends `cancelled` at once, no `verified` |

A manually forced cycle is the exception to the last two rows: it judges the
device regardless of suppression, still resolving to a real `verified` or
`unreachable`.

`loop_detected` is the engine's own automatic suppression: when enforcements
exceed `max_enforcements_per_minute`, the rule suppresses itself and emits
`loop_detected` with `suppressed_until` and `limit`.

Suppression **outlives disable and master-off.** Turning the rule's switch or
the hub master off and back on does not clear it: a rule re-enabled inside its
window comes back `suppressed` and stays paused until the window ends. To lift
it early use `entity_guard.unsuppress` or the rule's **Clear suppression**
button. Lifting it fires no `entity_guard_*` event. If the rule is enabled, the
master switch is on and startup grace is over, every target is re-checked right
away, the same as when the window ends on its own. The window is stored with the
rule and survives a restart.

---

## 7. Conditions (a.k.a. flags)

A rule may carry optional **conditions** — extra entity/state pairs that must
**all** be true for the rule to act (config flow: "Conditions (optional)"). A
condition whose entity is offline (`unavailable`/`unknown`) or missing counts
as **unmet**, so the rule holds off rather than acting on a half-known state.
For the same reason the config flow rejects `unavailable` / `unknown` / `none` as a condition's match state (in the create flow, and under **Edit conditions** → **Add condition** / **Replace all conditions**).
When a condition goes unmet during a verify window the cycle drops with reason
`flags_unmet`.

> **Terminology note.** "conditions" is the user-facing term throughout the UI.
> Internally the code calls these `flags` (the config keys, the `Flag` model,
> `flags_match`) — same feature, two names: one for users, one in the source.

---

## 8. Dead-device flood guard

On a dead device the verify cycle would exhaust and retry every ~5 s. To keep
that off the event bus, `unreachable` and its sibling
`skipped(unreachable_after_retries)` fire **once per fresh exhaustion streak** —
one pulse when the target first goes silent, then quiet however long it stays
dead. Any state event from the target resets the streak — including an
attribute-only update and a drop to or return from `unavailable`/`unknown`
(§9) — so a later exhaustion fires them again. A device that flaps between
offline and online fires them again after each flap.

**Chatty but non-compliant devices are retried, by design.** Any state event
from the target, including an attribute-only update (power, RSSI, …) while it
still violates the rule, starts the verify count over and re-triggers a normal
(counted) enforce, unless a debounce cooldown holds it. A device that ignores
the command but keeps reporting more often than every ~5 s therefore never
reaches `unreachable`. With loop protection on (the default), the counted
re-enforces trip it: the rule is suppressed with `loop_detected` (cause
`rate_limit`), not `unreachable`. With loop protection off (limit 0), Entity
Guard keeps commanding the device indefinitely: a corrective every ~5 s plus one
enforce per chatter event.

---

## 9. Self-heal streak lifecycle (the dead-device budget)

The kill-switch streak (`CONSECUTIVE_EXHAUSTION_LIMIT` = 5 consecutive exhausted
self-heal cycles, §2 `unreachable_loop`) grants each target a budget of retries
before the rule auto-suppresses. What resets that streak to zero — granting a
fresh 5-cycle budget — is a fixed contract:

- **Any target state event resets it.** Every `state_changed` the target emits
  resets the streak: a new state, an attribute-only update (power, RSSI, …), and
  also a drop to `unavailable`/`unknown` or a return from it. The target is
  talking on the bus, so it earns a fresh budget — even if it is still not in
  the desired state. "Recovery" here means *the target reported something*, not
  *reached desired*: a device that was offline and returns as `off` while the
  rule wants `on` gets a fresh budget and is re-enforced. The streak is
  deliberately NOT gated on reaching desired, or on the target being online. A
  device that keeps reporting between self-heal cycles (attribute chatter, or
  flapping offline/online) therefore never accrues the 5-cycle streak and never
  trips `unreachable_loop`; with loop protection on it ends as `loop_detected`
  (`rate_limit`) instead (§8).

- **Re-enabling the rule resets it.** Disabling a rule then re-enabling it starts
  a fresh budget — a re-enable is treated like a recovery, so a rule you just
  turned back on never auto-suppresses on its first post-re-enable cycle because
  of a streak left over from before. The same holds across a hub master-switch
  off→on cycle.

What does NOT reset it:

- **Clear history (counters) does not reset it.** The Clear history (counters) action resets the
  visible/persisted counters (enforcements, skips, cooldowns, error counters, the
  `recently_enforced_*` pulses) but leaves a live in-memory self-heal streak in
  place — a history wipe reports stats, it does not abandon an in-flight healing
  cycle.

- **A suppression window expiring does not reset it.** After the kill-switch
  trips and the suppression window ends, a target that is still dead does not get
  a fresh budget: the first post-expiry exhaustion re-trips `unreachable_loop`
  immediately, and — per §8 — the `unreachable` event stays quiet (no state event
  arrived). A still-dead device is re-suppressed with minimal extra traffic;
  only a target state event (any kind, above) earns a new budget and a new
  `unreachable` pulse.

A reset only ever grants *more* retries, never fewer — it cannot cause a
premature `unreachable_loop` suppression. A genuinely, silently dead target (no
state events at all) accrues the streak uninterrupted and trips the kill-switch
at 5 as designed.

> **Follow-mode target "on" across multi-state domains.** The reached-check for a
> `dynamic_state` (follow) target reads a running MODE as on, not just the literal
> word `on`: a `climate` target counts as on in `heat`/`cool`/`auto`/`heat_cool`/
> `fan_only`/`dry`, a `water_heater` in `eco`/`electric`/`gas`/`heat_pump`/
> `high_demand`/`performance`, a `vacuum` in `cleaning`, a `cover` in `open`, a `lawn_mower` in
> `mowing`, a `media_player` in `on`/`playing`/`paused`/`idle`/`buffering` (only
> `off`/`standby` are off). Transient/error states (e.g. `returning`, `opening`/`closing`,
> `error`) are not "on". A jammed `lock` and a `vacuum`/`lawn_mower` in `error` are
> not "off" either: they are never at desired in any direction (see below). Binary and pinned domains — including `lock` (`unlocked`
> = on, `locked` = off) — keep the flat on/off vocabulary. This is what stops a
> correctly-running climate/water_heater follow target from being read as
> never-reached and looped into a spurious `unreachable_loop` (or, with verify off,
> `rate_limit`) suppression.
>
> **The follow SOURCE uses the same rule.** A source in one of those domains is
> read with the same per-domain on-states (a `climate` source in `heat` is on, so
> its target is driven on). Any other source state is on when it parses as a
> non-zero number (`1`, `1.0`; `0`/`0.0` are off) or is an on-ish word (`on`,
> `home`, `open`, `unlocked`, `playing`, `active`, `cleaning`, `mowing`, `true`);
> everything else is off. `follow_invert` flips the result.
>
> **Follow-mode on/off on native-state domains.** `lock`, `cover`, `valve`, `vacuum`
> and `lawn_mower` have no `turn_on`/`turn_off`, so a follow rule drives them with
> their own services:
>
> | Domain | Follow "on" | Follow "off" |
> |---|---|---|
> | lock | `lock.unlock` (→ `unlocked`) | `lock.lock` (→ `locked`) |
> | cover | `cover.open_cover` (→ `open`) | `cover.close_cover` (→ `closed`) |
> | valve | `valve.open_valve` (→ `open`) | `valve.close_valve` (→ `closed`) |
> | vacuum | `vacuum.start` (→ `cleaning`) | `vacuum.return_to_base` (→ `docked`) |
> | lawn_mower | `lawn_mower.start_mowing` (→ `mowing`) | `lawn_mower.dock` (→ `docked`) |
>
> Event `target` stays `follow:<source>:on|off`. Lock, cover and valve targets
> (climate targets too) require the safety acknowledgement when the rule is created, or when a target
> from a safety domain the rule has not been acknowledged for is added.
>
> A Dynamic state rule also needs targets that can be turned both on and off: a
> `climate` needs turn-on and turn-off support, a `water_heater` on/off support.
> Creating the rule, or editing its target entities, rejects a target list in
> which any target can't (the form shows the error). Saved rules are unchanged,
> and a target that is unavailable or has no state yet is accepted.
>
> A **`jammed` lock, or a `vacuum`/`lawn_mower` in `error`, is never compliant** in
> either direction: the rule enforces it (lock re-sends lock/unlock, the robot
> re-sends its dock/start service), and with verify on it runs its correctives and
> ends `unreachable` — it never fires `verified`. With verify on, a stuck target that
> stays silent is re-driven for at most 5 verify cycles, then the rule is
> auto-suppressed (`unreachable_loop`). A stuck target that keeps reporting resets
> that count (§9) and is bounded by the rate limit instead (`rate_limit`, §8).
> With verify off, a target that stays `jammed` / `error` is re-commanded once per
> jammed/error report: it gets one command, then another only when a new event
> arrives — the target reports another state change while stuck (e.g. an attribute
> update) or, for a follow rule, the source changes. If the rule's cooldown is
> enabled, events inside the cooldown are not acted on, and the target is re-checked
> once when the cooldown ends (§10). Each command counts toward
> `max_enforcements_per_minute`, so more than `max_enforcements_per_minute` reports
> within a minute end in `rate_limit` suppression (§2); with the limit at 0 nothing suppresses it. `unreachable_loop`
> exists only with verify on.
> The same rule applies to fixed-state lock, vacuum and lawn_mower rules: jammed /
> error is always a violation and never confirms `verified`, even when it is not
> one of the rule's trigger states. Re-sending the command to a jammed or errored
> target is intended, and bounded by the verify retries, the rate limit and loop
> protection (15-min auto-suppression).
> Any other state outside the "on" set counts as "off", so with desired "off" an
> `idle`/`paused` vacuum reads compliant. A target still
> moving (`opening`/`closing`, `locking`/`unlocking`, `returning`) toward the
> desired state is not re-commanded while it moves, verify on or off, up to its
> transit cap. A target moving away from the desired state, or stuck past the
> cap, is re-commanded once per transit episode and direction (a state change
> starts a new episode, a source flip is a new demand), so a healthy slow mover
> isn't suppressed by loop protection. With verify on, the verdict waits for the
> end state — see §4.

---

## 10. Debounce cooldown and sticky ERROR

**Debounce is a post-enforcement lockout.** With debounce enabled, each successful (non-corrective) enforcement starts a per-target cooldown of `debounce_seconds`. A drift inside the cooldown is not acted on, and status stays `cooldown` unless a higher-priority status applies (`enforcing`, `master_disabled`, `disabled`, `pending`, `verifying`, `starting`, `error`, `suppressed` or `conditional`). When the cooldown ends (or you press **Reset cooldowns**, which ends it early), Entity Guard re-checks that target once and enforces if it is still wrong. The re-check obeys every normal gate: nothing happens if the rule is disabled, the master switch is off, the rule is suppressed, its conditions are unmet, or startup grace is still running. Only current targets are re-checked. The cooldown-end timer is re-armed after a restart or reload (when startup grace ends), on re-enable and on master-ON, so a restored cooldown ends on time. (A suppression does not stop the timer, and every target is re-checked when the suppression ends.) A target that keeps drifting is therefore re-enforced at most once per debounce window. With verify on, a target whose verify cycle is still open when its cooldown ends is not re-checked; that cycle's own deadline judges it, so the reported attempts stay accurate.

**ERROR is sticky.** After `ERROR_THRESHOLD` (3) consecutive failed service calls (the call raised, or timed out after 30 s) the rule shows `error` and keeps it through every repaint: skips (`source_offline`, `source_value_unavailable`, color skips, `no_service_mapping`, `member_unavailable`), condition and source changes, cooldown hits, pending delays, manual suppression and loop-protection suppression. Only a command in flight (`enforcing`) and a verify cycle (`verifying`) show over it, and `error` returns when they end. It also survives turning the rule or the hub master switch off and on, and a Home Assistant restart or rule reload: while the rule or the master is off the status shows `disabled` / `master_disabled`, and `error` returns when it is switched back on. A target that becomes compliant on its own or by hand does **not** clear it, because that is not an Entity Guard success. It clears after **one** successful Entity Guard enforcement, or via the **Clear history (counters)** button / `entity_guard.clear_history`. Three new consecutive failures after that bring it back.

**Reset cooldowns and Clear history.** Neither touches suppression: an active window keeps running and still ends on time.
- **Reset cooldowns** ends every cooldown of the rule now, re-checks those targets once like a cooldown that ends on its own, and switches off the `recently_enforced*` pulses. It keeps the counters, the rate-limit window and an `error` status.
- **Clear history (counters)** / `entity_guard.clear_history` resets the enforcement and skip counters (today and total), last enforced, the cooldowns, the rate-limit window and the `recently_enforced*` pulses, and clears an `error` status. It keeps the self-heal streak (§9).

**Startup grace is dormant.** For the startup grace window (60 s by default; the rule shows `starting`) the rule ignores every event: condition, target and source changes, including an entity that is both a condition and a target. Status stays `starting` and nothing is enforced; condition changes still refresh the card's condition rows. When grace ends, every target is checked once against the current conditions.

> **Grace length override.** The `EG_STARTUP_GRACE_SECONDS` environment variable on the Home Assistant process sets the grace length in whole seconds. It is read once, when Home Assistant first loads Entity Guard, so a change needs a Home Assistant restart. A value that is not a whole number falls back to 60. The variable is meant for test and smoke runs; leave it unset in normal use.

---

## 11. Per-target compliance (`target_compliance`)

The rule status sensor has an attribute `target_compliance: {entity_id: true | false | null}`. Each value is computed with the engine's own trigger decision.
- `true`: the target is online and the rule would not enforce it.
- `false`: the rule would enforce it. A jammed lock, or a vacuum / lawn mower in `error`, is always `false` (fixed and follow rules): it is at the desired state in neither direction.
- `null`: not judged. The target is unavailable, unknown or missing; a follow rule's source is offline or missing its value; an attribute rule (fixed or follow, numeric or color) targets a device that is off (a light or fan not `on`, a media player `off` or `standby`, a climate or water heater `off`); the target's attribute is missing, even on a light that is on (any attribute mode), or is non-numeric for a numeric attribute; the target is still moving — in a transit state such as `opening`, `unlocking` or `returning` (§4) that it entered less than its transit cap ago (120 s; 600 s for vacuum and lawn_mower), unless that state is the rule's own fixed target state; past the cap the target is judged normally (a stuck Follow target reads `false` in either direction until it lands, because the rule re-commands it once per transit episode and direction); or the decision skipped the target.

Conditions, suppression, and enabled/master state are not part of the verdict; the rule's status reports those. Enforcement is unchanged by a `null` verdict. The map is recomputed on every target, source and condition state change. A sensor update is pushed for it only when the map actually changes. The attribute is excluded from the recorder.

Follow (dynamic_state) rules also publish `follow_desired_state: {entity_id: state}`: the state each target should be in, in the target domain's own words (lock `unlocked`/`locked`, cover and valve `open`/`closed`, vacuum `cleaning`/`docked`, lawn_mower `mowing`/`docked`, everything else `on`/`off`). It is `null` when the source is offline or the rule is not a follow rule, and it is excluded from the recorder.

`entity_guard.list_rules` returns a short summary of every rule in one call. It takes no fields and only returns a response (`{"rules": [...]}`), one entry per rule: `rule_id`, `name`, `target_entities`, `mode` (`fixed_state`, `fixed_attribute`, `dynamic_state` or `dynamic_attribute`), `status` (the same value as the status sensor), `enabled` and `suppressed_until` (ISO time, or `null`). It does not include `target_compliance` or `follow_desired_state`; read those from the status sensor.

---

## 12. Panic stop

`entity_guard.panic_stop` is the emergency kill. It takes no fields. For
**every** rule, in order, it:

1. **Disables the rule** — the same as turning the rule's **Enabled** switch
   off. Pending (delayed) enforcements are cancelled.
2. **Clears all cooldowns** — like the **Reset cooldowns** button. This also
   switches off the rule's `recently_enforced*` pulses. It does not clear an
   `error` status. Reset cooldowns normally re-checks the targets (§10); here the
   rule is already disabled (step 1), so that re-check sends nothing.
3. **Suppresses the rule for 60 minutes** — the same as `entity_guard.suppress`
   with `duration_minutes: 60`.

Then, once for the whole integration, it:

4. **Turns the hub master switch off.**

A failure on one rule is logged and the remaining rules are still stopped. A
command already on the wire is not recalled (same as §6). A multi-target
**Test enforce** that is running when the stop lands is aborted: the target
being commanded finishes, and the remaining targets are not commanded.
Enforces for other targets queued behind it re-check the gates and are dropped.

**Events fired:**

| Event | When | Payload notes |
|---|---|---|
| `cancelled` · `disabled` | once per target whose verify cycle was armed at the moment of the stop (verify-on rules only) | `forced` keeps the cycle's origin (`true` for a manual force) |
| `suppressed` | once per rule | `suppressed_until` = stop time + 60 min; `user_id` = the caller |
| `loop_detected` | **never** | panic stop is a manual suppression, not loop protection |

The disable runs first, so an armed verify cycle always drops as
`cancelled(disabled)` — never `cancelled(suppressed)` or `cancelled(master_off)`.
Step 2 clears the cancelled pulse in the same step, so the
**Recently enforced (cancelled)** sensor flips on and straight back off: trigger
automations on the `cancelled` event, not on that sensor.

**Everything survives a restart.** The disabled switches and the suppression
window are stored with each rule; the master switch state is stored on the hub.
The 60-minute window is wall-clock: it ends 60 minutes after the stop, even if
the rule stays disabled or Home Assistant restarts in between.

**Without a hub entry, master-off is not stored.** The master switch lives on
the hub entry. Entity Guard recreates a missing hub when a rule loads, and
straight away if the hub is deleted while rules exist. If `panic_stop` runs
while no hub entry exists, the master-off is held only in memory. A hub created
before the next restart keeps it off. After a restart without one, the master
is back on. The rules themselves stay disabled and suppressed, because those are
stored with each rule.

**Status after a panic stop:** `master_disabled` → (master back on) `disabled`
→ (rule back on, still inside the window) `suppressed`. A rule that was in sticky `error` before the stop shows `error` instead of `suppressed` once it is back on (§10).

**Recovering early (before the 60 minutes are up).** Turning the switches back
on is **not** enough — the suppression outlives the disable (§6). Do this:

1. Turn the hub **Master enabled** switch back on (once).
2. For each rule, clear the suppression: press the rule's **Clear suppression**
   button, or call `entity_guard.unsuppress` with the rule's `rule_id`.
3. For each rule, turn its **Enabled** switch back on.

Steps 2 and 3 can run in either order; whichever runs last re-checks the rule's
targets right away and enforces any that drifted while it was stopped.

After the 60 minutes, step 2 is not needed: the window has ended on its own, and
the rule re-checks its targets as soon as it is enabled again.

---

## 13. Enforcement delay and `pending`

A rule can wait before it enforces. The wait is in seconds, 0–86400. 0 (the default) means act at once.

- Fixed rules and follow attribute rules (`dynamic_attribute`) have one delay, `delay_seconds`.
- Follow state rules (`dynamic_state`) have two: **Delay when turning on** (`delay_on_seconds`) and **Delay when turning off** (`delay_off_seconds`). The direction is the one the target is driven to, after `follow_invert`. One direction can be 0 (act at once) while the other waits. A direction with no value of its own uses `delay_seconds`.

**`pending`.** The countdown starts when a target drifts and the rule decides to enforce it. Each target has its own countdown. While any countdown runs, the status is `pending` and `binary_sensor.<rule>_pending` is on, unless `disabled` or `master_disabled` applies, a sticky `error` is set, or a command is being sent (`enforcing`). `pending` outranks `verifying`, `starting`, `suppressed`, `conditional` and `cooldown`. The status sensor's `pending_enforcement_due` attribute shows when each target's countdown ends.

A drift inside a debounce cooldown does not start a countdown; it is dropped (§10). Any new state event from the target (an attribute-only update counts), from the source or from a condition entity re-checks the target. If it still needs the command, its countdown starts again from the full delay for the current direction. So a target that reports more often than the delay is not enforced until it stays quiet for the whole delay.

**What cancels a countdown.** Nothing is sent when, before the countdown ends:

- the target is back at the desired state, or a skip applies (`skipped` fires);
- the rule's conditions go unmet;
- the rule is suppressed: manually, by loop protection or by `panic_stop` (§6, §12);
- the rule is disabled or the hub master switch is turned off.

**When the countdown ends**, the rule checks again before it sends. The rule must be enabled, the master switch on and the rule not suppressed. The target's live state must still need the command, and the conditions must be met. On a follow rule the source is read again too, so if the target is now correct, nothing is sent. A skip found at this point fires `skipped`. Otherwise the rule enforces as usual.

**Not kept across a restart.** A countdown lives in memory only. A Home Assistant restart or rule reload drops it. When startup grace ends, the target is checked again (§10) and a still-wrong target starts a fresh countdown.

**Other paths.** The self-heal re-enforce after a verify cycle exhausts (§9) also waits the delay for the current direction, and the rule shows `pending` while it waits. A **Test enforce** press does not wait: it sends at once (§5).

---

## 14. `recently_enforced*` pulse sensors

Each rule has up to four pulse sensors. Each one turns on for 30 seconds (`RECENTLY_ENFORCED_WINDOW_SECONDS`) when its event fires, then turns off by itself.

| Sensor | Turns on when | Exists |
|---|---|---|
| **Recently enforced** (`binary_sensor.<rule>_recently_enforced`) | `enforced` fires: a command was sent and returned without error. This includes verify correctives and **Test enforce** presses. | always |
| **Recently enforced (verified)** (`binary_sensor.<rule>_recently_enforced_verified`) | `verified` fires | verify on only |
| **Recently enforced (unreachable)** (`binary_sensor.<rule>_recently_enforced_unreachable`) | `unreachable` fires (once per dead-device streak, §8) | verify on only |
| **Recently enforced (cancelled)** (`binary_sensor.<rule>_recently_enforced_cancelled`) | `cancelled` fires (never for `unloaded`, §4) | verify on only |

The pulse contract:

- **Rule-wide.** There is one sensor of each kind per rule, not one per target. An event for any target pulses it.
- **Re-trigger.** If the sensor is already on when its event fires again, it turns off and straight back on, and the 30 seconds start again from the new event. A state trigger with `to: "on"` therefore fires once per event.
- **One verdict at a time.** The verified, unreachable and cancelled sensors exclude each other: when one turns on, the other two turn off at once. **Recently enforced** is not part of this group; it can be on at the same time as any verdict sensor.
- **Early off.** The **Reset cooldowns** button (also step 2 of `panic_stop`, §12) and the **Clear history (counters)** button / `entity_guard.clear_history` turn all four off at once.
- **Not stored.** The pulses live in memory only. After a restart or rule reload all four start off.
- **Verify off.** Turning verify off disables the three verify sensors (they are not deleted). Turning it back on enables them again.
- **Attributes.** All four carry `rule_name`, `target_entities`, `target_entity_names`, `target` and `delay_seconds`. On follow rules `target` is the live desired value. On follow state rules (`dynamic_state`) `delay_seconds` is the delay for the current direction (§13).

---

## 15. Repair issues and notifications

Entity Guard raises these cards under **Settings → System → Repairs**. All are
warnings. None has a fix button: fix the rule or the entity, and the card clears.
Home Assistant does not keep these cards across a restart; each row says what
raises a card again.

| Repair | Raised when | Clears when |
|---|---|---|
| `target_entity_missing` | a target, or a follow rule's source, is gone: it is not in the entity registry and has no state. Checked once Home Assistant has started, each time the rule loads, and when a watched entity is renamed or removed. The rule keeps watching the old entity id and can no longer enforce it. Entity Guard does not re-point the rule for you. | a later check finds every entity again (for example after you edit the rule, or rename the entity back), or the rule is deleted |
| `flag_entity_missing` | the same check, for the rule's condition entities. A missing condition counts as unmet (§7), so the rule does not act. | same as `target_entity_missing` |
| `unsupported_domain` | an enforce hits `no_service_mapping` (§2) and Entity Guard has no recipe for the target's domain. One card per domain, shared by every rule that hits it. **Learn more** opens a GitHub form with the domain filled in. | the rule that raised it is edited, reloaded or deleted, and no other loaded rule still holds it; or Home Assistant restarts. A rule that is still unsupported raises it again on its next enforce. |
| `unsupported_state` | an enforce hits `no_service_mapping` on a state-mode rule: Entity Guard knows the domain, but not this state. One card per domain and state. **Learn more** opens a GitHub form with the domain and state filled in. | same as `unsupported_domain` |
| `migrated_follow_no_source` | a pre-release Follow rule was migrated to Dynamic state without a source entity, so it never enforces. | a source entity is added to the rule, the rule is deleted, or Home Assistant restarts. It is raised only once, during the migration, so after a restart it does not come back, even if the rule still has no source. |

Loop protection does not use Repairs. When a rule suppresses itself
(`loop_detected`, either cause, §2), Entity Guard posts a persistent
notification titled "Entity Guard loop detected". There is one per rule: a
repeat trip replaces it. It stays until you dismiss it or Home Assistant
restarts. Its text names the cause: too many enforcements per minute, or a
target that never reached the desired state after 5 verify cycles.

---

## 16. Triggers, diagnostics and logbook

**Two kinds of trigger, same seven events.** Both fire on the events in §2.

| | Device trigger | Integration trigger |
|---|---|---|
| Where | on each rule's device in the automation editor (the hub device offers none) | in the general trigger picker, named "Entity Guard: …" |
| Scope | that one rule | one rule if **Rule** is set; any rule if it is left empty |
| Works like | an `event` trigger on the event, filtered to the rule's `rule_id` | the same, with the rule filter optional |
| Trigger data | the event, as for an `event` trigger | `rule_id`, `rule_name`, `entity_id`, `event_type`, and the full payload in `event_data` |
| Rule deleted | the automation fails validation (unknown device); if it is already attached, it matches nothing | the automation fails validation; if it is already attached, it matches nothing. It never widens to any rule. |

**Diagnostics.** Each entry has **Download diagnostics**. A rule entry gives its
config entry (data and options), its rule config, and its live state: status,
counters, cooldowns, pending enforcements, suppression, error count and last
error, the rate-limit window, and each target's last outcome. The hub entry
gives its config entry, the master switch state and the list of rule entry ids.
The user id of whoever last triggered an enforce is redacted. Entity ids are
kept, because they are what the dump is for.

**Logbook.** All seven events appear in the logbook under the rule's name. Each
line is attached to the event's `entity_id` (§2): the rule's status sensor for
most events, the target for `skipped` and `loop_detected`. Examples:
`enforced light.lamp → on`, `skipped light.lamp (light_off)`,
`verify cancelled for light.lamp → on (target_offline)`,
`rate limit hit — rule auto-suppressed`. If the logbook integration is not
loaded when Entity Guard starts, Entity Guard logs a warning and its events do
not appear there.
