// Unit tests for the Entity Guard card's pure rendering logic.
//
// Harness note: the card is loaded via ./_harness.mjs, which stubs the browser
// globals the card reads at module-load and captures the card class. The
// methods under test use no `this` state, so they are reached off the
// prototype with a bare `{}` receiver.
//
// Highest-value tests here are the backend-parity guards: the card carries a
// hand-copied duplicate of ATTRIBUTE_DISPLAY_NAMES (const.py) for labels. The
// parity test parses const.py and fails if the two drift. Per-target ✓/⚠ is NOT
// mirrored: the card renders the engine-published target_compliance map.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { Card, CardEditor } from "./_harness.mjs";

const bare = {};
const read = (rel) =>
  readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf8");
const constPy = read("../../custom_components/entity_guard/const.py");
const cardJs = read(
  "../../custom_components/entity_guard/frontend/entity-guard-card.js",
);

// Backend-parity guard: every STATUS_* the engine can emit (const.py
// STATUS_VALUES) must have a label AND a color in the card's two maps, else the
// card falls back to the raw enum string / conditional color. Fails on drift —
// the exact failure that let "verifying" ship with no card entry.
test("STATUS_VALUES parity: card maps cover every engine status", () => {
  const statuses = [
    ...constPy.matchAll(/^STATUS_[A-Z_]+ = "([a-z_]+)"$/gm),
  ].map((m) => m[1]);
  assert.ok(statuses.length >= 10, "parsed the STATUS_* consts");
  const mapKeys = (name) => {
    const body = cardJs.match(new RegExp(`const ${name} = \\{([^}]*)\\}`))[1];
    return [...body.matchAll(/^\s*([a-z_]+):/gm)].map((m) => m[1]);
  };
  const labels = mapKeys("STATUS_LABELS");
  const colors = mapKeys("STATUS_COLORS");
  for (const s of statuses) {
    assert.ok(labels.includes(s), `STATUS_LABELS missing "${s}"`);
    assert.ok(colors.includes(s), `STATUS_COLORS missing "${s}"`);
  }
});

test("_formatSeconds: sub-minute shows bare seconds", () => {
  assert.equal(Card.prototype._formatSeconds.call(bare, 0), "0 s");
  assert.equal(Card.prototype._formatSeconds.call(bare, 59), "59 s");
});

test("_formatSeconds: 60 s rolls to '1 min', not '0 min 60 s'", () => {
  assert.equal(Card.prototype._formatSeconds.call(bare, 60), "1 min");
  assert.equal(Card.prototype._formatSeconds.call(bare, 90), "1 min 30 s");
});

test("_formatSeconds: hours drop zero sub-units", () => {
  assert.equal(Card.prototype._formatSeconds.call(bare, 3600), "1 h"); // no 0 min 0 s
  assert.equal(Card.prototype._formatSeconds.call(bare, 3660), "1 h 1 min"); // no 0 s
  assert.equal(Card.prototype._formatSeconds.call(bare, 3661), "1 h 1 min 1 s");
  assert.equal(Card.prototype._formatSeconds.call(bare, 3601), "1 h 0 min 1 s"); // rem>0, m==0
});

test("_attributeDisplayName: unknown name is prettified", () => {
  assert.equal(
    Card.prototype._attributeDisplayName.call(bare, "fan_speed"),
    "Fan speed",
  );
});

// Bug 1 regression: a condition's snapshot value must be labelled by that value,
// not by the entity's live state. HA's formatEntityState labels stateObj.state
// (connectivity device_class: on->"Connected", off->"Disconnected"). Passing the
// LIVE state object while the snapshot differs mislabelled the row as
// "Connected (off)". _formatHypotheticalState builds a fake state with
// state=rawValue so the label tracks the value.
test("_formatHypotheticalState: labels the raw value, not the live state", () => {
  const formatEntityState = (st) =>
    st.state === "on" ? "Connected" : "Disconnected";
  const ctx = {
    _applyStateFormat: Card.prototype._applyStateFormat,
    hass: {
      formatEntityState,
      states: {
        "binary_sensor.chandelier_online": {
          state: "on", // live: Connected
          attributes: { device_class: "connectivity" },
        },
      },
    },
  };
  assert.equal(
    Card.prototype._formatHypotheticalState.call(
      ctx,
      "binary_sensor.chandelier_online",
      "off",
    ),
    "Disconnected (off)",
  );
  assert.equal(
    Card.prototype._formatHypotheticalState.call(
      ctx,
      "binary_sensor.chandelier_online",
      "on",
    ),
    "Connected (on)",
  );
});

// Bug 1 render-path lock: the defect was the CALL-SITE in _renderConditions
// (it passed the live state object), not the helper. This drives _renderConditions
// directly and asserts the rendered row labels the SNAPSHOT value, so reverting
// the call-site swap (back to _formatStateDisplay(st, …)) fails here — the direct
// helper test above would stay green on that revert and miss it.
test("_renderConditions renders the snapshot label, not the live-state label", () => {
  const formatEntityState = (st) =>
    st.state === "on" ? "Connected" : "Disconnected";
  const entity = "binary_sensor.chandelier_online";
  const ctx = {
    _applyStateFormat: Card.prototype._applyStateFormat,
    _formatStateDisplay: Card.prototype._formatStateDisplay,
    _formatHypotheticalState: Card.prototype._formatHypotheticalState,
    _handleEntityClick() {},
    hass: {
      formatEntityState,
      states: {
        // Live state is "on" (Connected); the condition snapshot below is "off".
        [entity]: { state: "on", attributes: { device_class: "connectivity" } },
        "sensor.rule_status": {
          attributes: {
            flags: [
              { entity, required: "on", current: "off", matches: false },
            ],
          },
        },
      },
    },
  };
  const out = Card.prototype._renderConditions.call(ctx, {
    status: "sensor.rule_status",
  });
  const text = out.__html;
  // The off snapshot must read "Disconnected (off)" — the live "Connected" label
  // paired with "(off)" is the bug.
  assert.match(text, /Disconnected \(off\)/);
  assert.doesNotMatch(text, /Connected \(off\)/);
});

// #48 guard: a malformed flag entry (null / non-object) from the HA status
// sensor must not throw the whole render — the bad row is skipped.
test("_renderConditions skips a malformed flag entry without throwing", () => {
  const good = "binary_sensor.ok";
  const ctx = {
    _applyStateFormat: Card.prototype._applyStateFormat,
    _formatStateDisplay: Card.prototype._formatStateDisplay,
    _formatHypotheticalState: Card.prototype._formatHypotheticalState,
    _handleEntityClick() {},
    hass: {
      formatEntityState: (st) => st.state,
      states: {
        [good]: { state: "on", attributes: {} },
        "sensor.rule_status": {
          attributes: {
            // null + a non-object entry alongside a valid one
            flags: [null, "oops", { entity: good, required: "on", current: "on", matches: true }],
          },
        },
      },
    },
  };
  // Must not throw, and the valid row still renders.
  const out = Card.prototype._renderConditions.call(ctx, { status: "sensor.rule_status" });
  assert.match(out.__html, /binary_sensor\.ok|on/);
});

// #48 guard: _applyStateFormat must not throw when formatEntityState returns a
// non-string (e.g. a numeric device_class) — it coerces before toLowerCase.
test("_applyStateFormat coerces a non-string label without throwing", () => {
  const ctx = { hass: { formatEntityState: () => 42 } };
  // rawValue non-numeric so it passes the parseFloat guard and reaches the label path.
  const out = Card.prototype._applyStateFormat.call(ctx, { state: "x" }, "active");
  assert.equal(typeof out, "string");
  assert.match(out, /42/);
});

// #48 behavior: _loadEntries leaves _entries === null on a WS failure so the
// editor retries on the next update instead of sticking on "No rules".
test("_loadEntries leaves _entries null on a websocket failure", async () => {
  const ctx = {
    _entries: null,
    _loading: false,
    hass: { callWS: async () => { throw new Error("ws down"); } },
    requestUpdate() {},
  };
  await CardEditor.prototype._loadEntries.call(ctx);
  assert.equal(ctx._entries, null);
  assert.equal(ctx._loading, false);
});

test("parity: _attributeDisplayName matches ATTRIBUTE_DISPLAY_NAMES in const.py", () => {
  // const.py keys are ATTR_* constants, values are the display strings. We
  // assert every display string in the dict is produced by the JS map for its
  // matching key. Map ATTR_* -> literal key via the HA constant names the card
  // hard-codes (brightness, volume_level, …).
  const attrConst = {
    ATTR_BRIGHTNESS: "brightness",
    ATTR_VOLUME_LEVEL: "volume_level",
    ATTR_TEMPERATURE: "temperature",
    ATTR_PERCENTAGE: "percentage",
    ATTR_RGB_COLOR: "rgb_color",
    ATTR_COLOR_TEMP_KELVIN: "color_temp_kelvin",
  };
  const block = constPy.match(/ATTRIBUTE_DISPLAY_NAMES[^=]*=\s*\{([^}]*)\}/s);
  assert.ok(block, "ATTRIBUTE_DISPLAY_NAMES dict not found in const.py");
  const pairs = [...block[1].matchAll(/(\w+):\s*"([^"]+)"/g)];
  assert.ok(pairs.length >= 6, "expected 6+ display-name entries");

  for (const [, constName, display] of pairs) {
    const key = attrConst[constName];
    assert.ok(key, `unmapped ATTR constant ${constName} — update the test`);
    assert.equal(
      Card.prototype._attributeDisplayName.call(bare, key),
      display,
      `JS label for "${key}" drifted from const.py`,
    );
  }
});

// Feature A: per-target outcome panel. Minimal render — only non-ok targets.
test("_renderTargetOutcomes shows failed + no_service_mapping, hides benign skips", () => {
  const ctx = {
    _handleEntityClick() {},
    hass: {
      states: {
        "light.bedroom": { state: "off", attributes: { friendly_name: "Bedroom" } },
        "light.kitchen": { state: "on", attributes: { friendly_name: "Kitchen" } },
        "light.hall": { state: "off", attributes: { friendly_name: "Hall" } },
        "climate.den": { state: "off", attributes: { friendly_name: "Den" } },
        "fan.attic": { state: "off", attributes: { friendly_name: "Attic" } },
      },
    },
  };
  const refs = {
    targetOutcomes: {
      "light.kitchen": { outcome: "ok", reason: null, error: null, at: "t" },
      // benign wait — must be HIDDEN
      "light.hall": { outcome: "skipped", reason: "light_off", error: null, at: "t" },
      "fan.attic": { outcome: "skipped", reason: "target_off", error: null, at: "t" },
      // real failure — shown
      "light.bedroom": {
        outcome: "failed",
        reason: "service_call_failed",
        error: "device offline",
        at: "t",
      },
      // misconfig skip — shown
      "climate.den": {
        outcome: "skipped",
        reason: "no_service_mapping",
        error: null,
        at: "t",
      },
    },
  };
  const out = Card.prototype._renderTargetOutcomes.call(ctx, refs);
  assert.match(out.__html, /Bedroom/); // failed → shown
  assert.match(out.__html, /device offline/);
  assert.match(out.__html, /Den/); // no_service_mapping → shown
  assert.doesNotMatch(out.__html, /Kitchen/); // ok → hidden
  assert.doesNotMatch(out.__html, /Hall/); // benign light_off skip → hidden
  assert.doesNotMatch(out.__html, /Attic/); // benign target_off skip → hidden
});

test("_renderTargetOutcomes renders nothing when all targets ok or empty", () => {
  const ctx = { hass: { states: {} } };
  const allOk = Card.prototype._renderTargetOutcomes.call(ctx, {
    targetOutcomes: { "light.a": { outcome: "ok" } },
  });
  // `nothing` stub is `?? ""` → flattens to empty, no section rendered.
  assert.equal(allOk.__html ?? allOk, "");
  const empty = Card.prototype._renderTargetOutcomes.call(ctx, { targetOutcomes: {} });
  assert.equal(empty.__html ?? empty, "");
});

test("_renderTargetOutcomes skips a malformed outcome entry without throwing", () => {
  const ctx = {
    _handleEntityClick() {},
    hass: { states: { "light.bedroom": { state: "off", attributes: {} } } },
  };
  const refs = {
    targetOutcomes: {
      "light.null": null,
      "light.str": "oops",
      "light.bedroom": {
        outcome: "failed",
        reason: "service_call_failed",
        error: null,
        at: "t",
      },
    },
  };
  const out = Card.prototype._renderTargetOutcomes.call(ctx, refs);
  // Does not throw; the valid actionable row renders, bad entries are dropped.
  assert.match(out.__html, /light\.bedroom|failed/);
});
// --- Feature B: status reason line (_renderReason) ---
//
// Drives _renderReason directly with a synthetic ctx (the _renderConditions
// pattern): hass.states carries the status sensor + any sibling sensors the
// branch reads, and we assert on the rendered fragment's __html. A `nothing`
// return is the harness's `nothing ?? ""` fallback → the empty string.

// Minimal ctx carrying only the helpers _renderReason reaches.
function reasonCtx(states) {
  return {
    _formatHypotheticalState: Card.prototype._formatHypotheticalState,
    _applyStateFormat: Card.prototype._applyStateFormat,
    _formatSeconds: Card.prototype._formatSeconds,
    _stateValue: Card.prototype._stateValue,
    hass: { states },
  };
}

test("_renderReason conditional: shows the first unmet flag", () => {
  const ctx = reasonCtx({
    "person.alice": { state: "home", attributes: { friendly_name: "Alice" } },
    "sensor.s": {
      attributes: {
        flags: [
          // first flag matches (skipped), second is the unmet one shown
          { entity: "x", required: "on", current: "on", matches: true },
          {
            entity: "person.alice",
            required: "not_home",
            current: "home",
            matches: false,
          },
        ],
      },
    },
  });
  const out = Card.prototype._renderReason.call(ctx, { status: "sensor.s" }, "conditional");
  assert.match(out.__html, /Waiting on: Alice = not_home/);
});

test("_renderReason conditional: no unmet flag → nothing", () => {
  const ctx = reasonCtx({
    "sensor.s": {
      attributes: { flags: [{ entity: "x", required: "on", current: "on", matches: true }] },
    },
  });
  const out = Card.prototype._renderReason.call(ctx, { status: "sensor.s" }, "conditional");
  assert.equal(out, "");
});

test("_renderReason conditional: empty/absent flags → nothing", () => {
  const ctx = reasonCtx({ "sensor.s": { attributes: {} } });
  const out = Card.prototype._renderReason.call(ctx, { status: "sensor.s" }, "conditional");
  assert.equal(out, "");
});

test("_renderReason cooldown: live countdown from absolute cooldown_ends (ticks)", () => {
  // Two future ends; the reason line takes the MAX remaining (mirrors the
  // engine's cooldown_remaining_seconds "largest remaining"). ~90s out → "1 min 30 s".
  const now = Date.now();
  const ctx = reasonCtx({ "sensor.s": { attributes: {} } });
  const out = Card.prototype._renderReason.call(
    ctx,
    {
      status: "sensor.s",
      cooldownEnds: {
        "light.a": new Date(now + 90_000).toISOString(),
        "light.b": new Date(now + 30_000).toISOString(),
      },
    },
    "cooldown",
  );
  // ceil of ~90s is 90 (or 89 if the ms clock already advanced) → accept either.
  assert.match(out.__html, /Cooldown 1 min (30|29) s/);
});

test("_renderReason cooldown: falls back to the frozen scalar when no end-times", () => {
  // No cooldown_ends (empty) → derive 0 → fall back to the scalar sensor value.
  const ctx = reasonCtx({
    "sensor.s": { attributes: { cooldown_ends: {} } },
    "sensor.cd": { state: "90" },
  });
  const out = Card.prototype._renderReason.call(
    ctx,
    { status: "sensor.s", cooldownEnds: {}, cooldownRemaining: "sensor.cd" },
    "cooldown",
  );
  assert.match(out.__html, /Cooldown 1 min 30 s/);
});

test("_renderReason cooldown: past-only ends and zero scalar → nothing", () => {
  const now = Date.now();
  const ctx = reasonCtx({
    "sensor.s": { attributes: {} },
    "sensor.cd": { state: "0" },
  });
  const out = Card.prototype._renderReason.call(
    ctx,
    {
      status: "sensor.s",
      cooldownEnds: { "light.a": new Date(now - 5000).toISOString() },
      cooldownRemaining: "sensor.cd",
    },
    "cooldown",
  );
  assert.equal(out, "");
});

test("_renderReason suppressed: future end shows absolute time + live remaining + reason", () => {
  const d = new Date(Date.now() + 12 * 60_000 + 4000); // ~12m 04s out
  const iso = d.toISOString();
  const when = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const ctx = reasonCtx({
    "sensor.s": { attributes: { suppression_reason: "manual 1h" } },
    "sensor.su": { state: iso },
  });
  const out = Card.prototype._renderReason.call(
    ctx,
    { status: "sensor.s", suppressedUntil: "sensor.su" },
    "suppressed",
  );
  // "Suppressed until HH:MM (12 min 4 s) — manual 1h" — tolerate the ±1s render drift.
  assert.match(
    out.__html,
    new RegExp(`Suppressed until ${when} \\(12 min [34] s\\) — manual 1h`),
  );
});

test("_renderReason suppressed: future end, no reason → time + live remaining", () => {
  const d = new Date(Date.now() + 90_000);
  const iso = d.toISOString();
  const when = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const ctx = reasonCtx({ "sensor.s": { attributes: {} }, "sensor.su": { state: iso } });
  const out = Card.prototype._renderReason.call(
    ctx,
    { status: "sensor.s", suppressedUntil: "sensor.su" },
    "suppressed",
  );
  assert.match(
    out.__html,
    new RegExp(`^<div class="reason">Suppressed until ${when} \\(1 min (30|29) s\\)</div>$`),
  );
});

test("_renderReason suppressed: past end → absolute time only, no remaining", () => {
  // End already passed (stale future render) → secsLeft<=0 → no "(…)" suffix.
  const d = new Date(Date.now() - 5000);
  const iso = d.toISOString();
  const when = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const ctx = reasonCtx({ "sensor.s": { attributes: {} }, "sensor.su": { state: iso } });
  const out = Card.prototype._renderReason.call(
    ctx,
    { status: "sensor.s", suppressedUntil: "sensor.su" },
    "suppressed",
  );
  assert.match(out.__html, new RegExp(`^<div class="reason">Suppressed until ${when}</div>$`));
});

test("_renderReason suppressed: reason only when time unavailable", () => {
  const ctx = reasonCtx({
    "sensor.s": { attributes: { suppression_reason: "panic" } },
    // suppressedUntil unavailable → _stateValue returns the null fallback
    "sensor.su": { state: "unavailable" },
  });
  const out = Card.prototype._renderReason.call(
    ctx,
    { status: "sensor.s", suppressedUntil: "sensor.su" },
    "suppressed",
  );
  assert.match(out.__html, /^<div class="reason">Suppressed — panic<\/div>$/);
});

test("_renderReason suppressed: neither time nor reason → nothing", () => {
  const ctx = reasonCtx({ "sensor.s": { attributes: {} }, "sensor.su": { state: "unknown" } });
  const out = Card.prototype._renderReason.call(
    ctx,
    { status: "sensor.s", suppressedUntil: "sensor.su" },
    "suppressed",
  );
  assert.equal(out, "");
});

test("_renderReason master_disabled: static line", () => {
  const ctx = reasonCtx({ "sensor.s": { attributes: {} } });
  const out = Card.prototype._renderReason.call(ctx, { status: "sensor.s" }, "master_disabled");
  assert.match(out.__html, /Master switch off/);
});

test("_renderReason: non-reason statuses return nothing", () => {
  const ctx = reasonCtx({ "sensor.s": { attributes: {} } });
  for (const s of ["armed", "enforcing", "pending", "error", "disabled", "starting"]) {
    const out = Card.prototype._renderReason.call(ctx, { status: "sensor.s" }, s);
    assert.equal(out, "", `status ${s} should produce no reason line`);
  }
});

test("_renderReason: no status entity → nothing", () => {
  const ctx = reasonCtx({});
  const out = Card.prototype._renderReason.call(ctx, { status: null }, "conditional");
  assert.equal(out, "");
});

// --- conditions gate (v0.5.1) ---
// The render() gate is `show_conditions` alone — the toggle fully governs the
// block. Prior to v0.5.1 it was `show_conditions || status === "conditional"`,
// which leaked the conditions block whenever the rule was CONDITIONAL even with
// the toggle off; that override was the bug. The full render() can't be driven
// (needs the whole hass shape), so these lock the real call site in the SOURCE
// rather than a hand-copy that can drift from it.

test("conditions gate: the status-override that leaked the block is gone from source", () => {
  // The exact buggy expression, in any spacing, must not reappear at the call site.
  const override = /show_conditions\s*\|\|\s*status\s*===\s*["']conditional["']/;
  assert.equal(
    override.test(cardJs),
    false,
    "render() must gate conditions on show_conditions alone, not re-add the status override",
  );
});

test("conditions gate: render() call site gates _renderConditions on show_conditions alone", () => {
  // Grab the ternary that decides _renderConditions and assert its condition is
  // the bare flag — `this._config.show_conditions ? this._renderConditions...`.
  const m = cardJs.match(
    /\$\{\s*([^?]*?)\s*\?\s*this\._renderConditions\(refs\)\s*:\s*nothing\s*\}/,
  );
  assert.ok(m, "could not find the _renderConditions render gate in the card source");
  assert.equal(m[1].trim(), "this._config.show_conditions");
});

// All six card section toggles: each render-gate's truthiness semantics must
// match its editor checkbox default, else a toggle lies about its own state.
// `!== false` = default-ON (shown unless explicitly turned off); plain truthy
// = default-OFF (hidden unless turned on). This is the audit that caught the
// show_conditions override — lock every toggle so none drifts the same way.
test("toggle audit: every section gate's default matches its editor checkbox", () => {
  // name → expected default: "on" (!== false guard) or "off" (plain truthy guard)
  const toggles = {
    show_stats: "on",
    show_last_enforced: "on",
    show_entities: "on",
    show_config: "off",
    show_conditions: "off",
    show_actions: "off",
  };
  for (const [name, def] of Object.entries(toggles)) {
    // Render-gate guard: default-ON reads `this._config.<name> !== false`;
    // default-OFF reads `this._config.<name>` with NO `!== false`.
    const onGuard = new RegExp(`this\\._config\\.${name}\\s*!==\\s*false`);
    const hasOnGuard = onGuard.test(cardJs);
    if (def === "on") {
      assert.ok(hasOnGuard, `${name}: expected default-ON guard (!== false) in render()`);
    } else {
      assert.equal(
        hasOnGuard,
        false,
        `${name}: default-OFF toggle must not use a !== false guard (would flip it ON by default)`,
      );
      // and it must still be referenced as a plain-truthy gate somewhere
      assert.ok(
        new RegExp(`this\\._config\\.${name}\\b`).test(cardJs),
        `${name}: referenced as a render gate`,
      );
    }
    // Editor checkbox default must agree: default-ON binds `.checked=${...!== false}`,
    // default-OFF binds `.checked=${!!this._config.<name>}`.
    const onCheckbox = new RegExp(`\\.checked=\\$\\{[^}]*${name}[^}]*!==\\s*false`);
    const offCheckbox = new RegExp(`\\.checked=\\$\\{\\s*!!this\\._config\\.${name}`);
    if (def === "on") {
      assert.ok(onCheckbox.test(cardJs), `${name}: editor checkbox must default ON (!== false)`);
    } else {
      assert.ok(offCheckbox.test(cardJs), `${name}: editor checkbox must default OFF (!!)`);
    }
  }
});

// _renderConditions still yields nothing when flags empty: it returns
// `nothing` on an empty/absent flags array, so even when the toggle is on the
// block renders blank rather than an empty "Conditions (0)" header.
test("conditions: empty flags still render nothing", () => {
  const ctx = {
    _applyStateFormat: Card.prototype._applyStateFormat,
    _formatStateDisplay: Card.prototype._formatStateDisplay,
    _formatHypotheticalState: Card.prototype._formatHypotheticalState,
    _handleEntityClick() {},
    hass: { states: { "sensor.s": { attributes: { flags: [] } } } },
  };
  const out = Card.prototype._renderConditions.call(ctx, { status: "sensor.s" });
  assert.equal(out, "");
});

// Feature F: the live-tick interval gate lives in the REAL updated() — drive it,
// not a copy of its predicate. updated() reads status via _findRuleEntities()/
// _stateValue() and must start a 1s interval for pending/cooldown/suppressed and
// CLEAR it on transition to any other status. Stubbing setInterval/clearInterval +
// the status source lets us assert the shipped behavior (so dropping "suppressed"
// from the gate, inverting the start/clear branch, or failing to clear all fail).
function runUpdated(statusSeq) {
  let intervalId = 0;
  const cleared = [];
  const origSI = globalThis.setInterval;
  const origCI = globalThis.clearInterval;
  globalThis.setInterval = () => ++intervalId;
  globalThis.clearInterval = (id) => cleared.push(id);
  const ctx = Object.create(Card.prototype);
  ctx._status = null;
  ctx.requestUpdate = () => {};
  ctx._findRuleEntities = () => ({ status: "sensor.r_status" });
  ctx._stateValue = () => ctx._status;
  const states = [];
  try {
    for (const st of statusSeq) {
      ctx._status = st;
      ctx.updated(new Map());
      states.push(ctx._countdownInterval != null);
    }
  } finally {
    globalThis.setInterval = origSI;
    globalThis.clearInterval = origCI;
  }
  return { states, cleared };
}

test("updated() starts the tick for pending/cooldown/suppressed, clears otherwise", () => {
  // Each ticking status, entered from idle, sets the interval.
  for (const s of ["pending", "cooldown", "suppressed"]) {
    const { states } = runUpdated([s]);
    assert.equal(states[0], true, `${s} must start the countdown interval`);
  }
  // Non-ticking statuses do not set it.
  for (const s of ["armed", "enforcing", "conditional", "error", "disabled", "master_disabled", "starting"]) {
    const { states } = runUpdated([s]);
    assert.equal(states[0], false, `${s} must not start the interval`);
  }
  // Transition cooldown -> armed clears the interval (no leak).
  const { states, cleared } = runUpdated(["cooldown", "armed"]);
  assert.equal(states[0], true, "cooldown starts it");
  assert.equal(states[1], false, "armed clears it");
  assert.ok(cleared.length >= 1, "clearInterval called on transition out");
});


// --- Verify row in the Configuration section (_renderConfig) ---
// Minimal ctx: _renderConfig reaches _formatSeconds + hass.states only when the
// attrs it renders require them (debounce). We drive the verify-row branch.
function configCtx(attrs) {
  return {
    _formatSeconds: Card.prototype._formatSeconds,
    _handleEntityClick() {},
    hass: { states: { "sensor.s": { attributes: attrs } } },
  };
}

test("_renderConfig shows a Verify row for a state-mode rule with verify_enabled", () => {
  const out = Card.prototype._renderConfig.call(
    configCtx({ mode: "fixed_state", verify_enabled: true }),
    { status: "sensor.s" },
  );
  assert.match(out.__html, /Verify/);
  assert.match(out.__html, /on/);
});

test("_renderConfig hides the Verify row on an attribute-mode rule", () => {
  const out = Card.prototype._renderConfig.call(
    configCtx({ mode: "fixed_attribute", verify_enabled: true }),
    { status: "sensor.s" },
  );
  // attribute mode -> no verify row even if the attr is present
  assert.ok(out === "" || !/Verify/.test(out.__html ?? ""));
});

test("_renderConfig verify switch entity is not mis-anchored to the enabled ref", () => {
  // The id regex /(_|^)enabled$/ matches switch.rule_verify_enabled, but the tk
  // guard (tk === 'enabled') must keep it out of the enabled ref. Stub
  // _findMatchIds so only the tk-guard logic in _findRuleEntities is exercised.
  const ctx = {
    _config: { rule_id: "rule" },
    _findMatchIds: () => [
      "switch.rule_verify_enabled",
      "switch.rule_enabled",
    ],
    hass: {
      entities: {
        "switch.rule_verify_enabled": { translation_key: "verify_enabled" },
        "switch.rule_enabled": { translation_key: "enabled" },
      },
      states: {
        "switch.rule_verify_enabled": { attributes: {} },
        "switch.rule_enabled": { attributes: {} },
      },
    },
  };
  const refs = Card.prototype._findRuleEntities.call(ctx);
  assert.equal(refs.enabled, "switch.rule_enabled");
});

test("_findRuleEntities: fallback (no translation_key) still anchors Enabled correctly", () => {
  // Registry-less fallback: tk is undefined for every id. The loose /_enabled$/
  // must NOT bind out.enabled to the verify_ or debounce_ switch.
  const ctx = {
    _findMatchIds: () => [
      "switch.rule_debounce_enabled",
      "switch.rule_verify_enabled",
      "switch.rule_enabled",
    ],
    hass: {
      entities: {}, // no registry entries -> tk undefined
      states: {
        "switch.rule_debounce_enabled": { attributes: {} },
        "switch.rule_verify_enabled": { attributes: {} },
        "switch.rule_enabled": { attributes: {} },
      },
    },
  };
  const refs = Card.prototype._findRuleEntities.call(ctx);
  assert.equal(refs.enabled, "switch.rule_enabled");
});

// Per-target ✓/⚠ comes from the engine-published target_compliance map
// (status sensor attribute). true → ✓, false → ⚠, null → neutral (offline /
// not judged), attribute absent (older backend) → neutral. No JS re-derivation.
const boundCtx = (states) =>
  Object.assign(Object.create(Card.prototype), {
    hass: { states },
    _handleEntityClick() {},
  });
const rowsFor = (out) => out.__html;

test("_renderBound state mode: ✓ / ⚠ / neutral straight from target_compliance", () => {
  const ctx = boundCtx({
    "sensor.rule_status": { state: "armed", attributes: {} },
    // Deliberately contradict any JS guess: state 'on' with trigger ['on'] but
    // engine says compliant; 'off' but engine says non-compliant.
    "switch.ok": { state: "on", attributes: { friendly_name: "OkSw" } },
    "switch.bad": { state: "off", attributes: { friendly_name: "BadSw" } },
    "switch.gone": { state: "unavailable", attributes: { friendly_name: "GoneSw" } },
  });
  const refs = {
    status: "sensor.rule_status",
    bound: ["switch.ok", "switch.bad", "switch.gone"],
    mode: "fixed_state",
    triggerStates: ["on"],
    targetState: "off",
    targetCompliance: { "switch.ok": true, "switch.bad": false, "switch.gone": null },
  };
  const html = rowsFor(Card.prototype._renderBound.call(ctx, refs));
  const row = (name) => html.slice(html.indexOf(name), html.indexOf(name) + 400);
  assert.match(row("OkSw"), /✓/);
  assert.doesNotMatch(row("OkSw"), /⚠/);
  assert.match(row("BadSw"), /⚠/);
  assert.match(row("BadSw"), /→ off/);
  assert.doesNotMatch(row("GoneSw"), /[✓⚠]/);
});

test("_renderBound follow mode: multi-state target judged by the map, not JS on-states", () => {
  const ctx = boundCtx({
    "sensor.rule_status": { state: "armed", attributes: {} },
    "climate.den": { state: "heat", attributes: { friendly_name: "Den" } },
  });
  const refs = {
    status: "sensor.rule_status",
    bound: ["climate.den"],
    mode: "dynamic_state",
    followDesiredState: { "climate.den": "on" },
    targetCompliance: { "climate.den": true },
  };
  const html = rowsFor(Card.prototype._renderBound.call(ctx, refs));
  assert.match(html, /✓/);
  assert.doesNotMatch(html, /⚠/);
});

test("_renderBound follow mode: ⚠ desired label is the engine's domain-native state (P-017)", () => {
  const ctx = boundCtx({
    "sensor.rule_status": { state: "armed", attributes: {} },
    "lock.door": { state: "locked", attributes: { friendly_name: "Door" } },
    "cover.blind": { state: "open", attributes: { friendly_name: "Blind" } },
    "vacuum.robo": { state: "cleaning", attributes: { friendly_name: "Robo" } },
  });
  const refs = {
    status: "sensor.rule_status",
    bound: ["lock.door", "cover.blind", "vacuum.robo"],
    mode: "dynamic_state",
    // Contradicts any JS on-ness guess: the label is whatever the engine says.
    followDesiredState: { "lock.door": "unlocked", "cover.blind": "closed", "vacuum.robo": "docked" },
    targetCompliance: { "lock.door": false, "cover.blind": false, "vacuum.robo": false },
  };
  const html = rowsFor(Card.prototype._renderBound.call(ctx, refs));
  const seg = (a, b) => html.slice(html.indexOf(a), b ? html.indexOf(b) : undefined);
  assert.match(seg("Door", "Blind"), /locked → unlocked ⚠/);
  assert.match(seg("Blind", "Robo"), /open → closed ⚠/);
  assert.match(seg("Robo"), /cleaning → docked ⚠/);
  assert.doesNotMatch(html, /→ (on|off) ⚠/);
});

test("_findRuleEntities: followDesiredState from the status sensor attr, null when absent", () => {
  const ctxWith = (attributes) => ({
    _findMatchIds: () => ["sensor.rule_status"],
    hass: {
      entities: { "sensor.rule_status": { translation_key: "status" } },
      states: { "sensor.rule_status": { state: "armed", attributes } },
    },
  });
  const map = { "lock.door": "locked" };
  assert.deepEqual(
    Card.prototype._findRuleEntities.call(ctxWith({ follow_desired_state: map }))
      .followDesiredState,
    map,
  );
  assert.equal(
    Card.prototype._findRuleEntities.call(ctxWith({})).followDesiredState,
    null,
  );
});

test("_renderBound attribute mode: rgb ⚠ / kelvin-tolerance ✓ / null neutral from the map", () => {
  const ctx = boundCtx({
    "sensor.rule_status": { state: "armed", attributes: {} },
    "light.yellow": { state: "on", attributes: { friendly_name: "Yellow", rgb_color: [255, 255, 0] } },
    "light.near": { state: "on", attributes: { friendly_name: "Near", rgb_color: [250, 5, 3] } },
    "light.off": { state: "off", attributes: { friendly_name: "OffLight" } },
  });
  const refs = {
    status: "sensor.rule_status",
    bound: ["light.yellow", "light.near", "light.off"],
    mode: "fixed_attribute",
    followAttribute: "rgb_color",
    attributeDesiredValue: [255, 0, 0],
    targetCompliance: { "light.yellow": false, "light.near": true, "light.off": null },
  };
  const html = rowsFor(Card.prototype._renderBound.call(ctx, refs));
  const seg = (a, b) => html.slice(html.indexOf(a), b ? html.indexOf(b) : undefined);
  assert.match(seg("Yellow", "Near"), /⚠/); // same red channel, engine says ⚠
  assert.match(seg("Near", "OffLight"), /✓/); // within ±10, engine says ✓
  assert.doesNotMatch(seg("Near", "OffLight"), /⚠/);
  assert.doesNotMatch(seg("OffLight"), /[✓⚠]/); // not judged → neutral
});

test("_renderBound: older backend without target_compliance → neutral, no hint", () => {
  const ctx = boundCtx({
    "sensor.rule_status": { state: "armed", attributes: {} },
    "switch.a": { state: "on", attributes: { friendly_name: "A" } },
    "light.b": { state: "on", attributes: { friendly_name: "B", brightness: 100 } },
  });
  for (const refs of [
    { mode: "fixed_state", triggerStates: ["on"], targetState: "off", bound: ["switch.a"] },
    { mode: "fixed_attribute", followAttribute: "brightness", attributeDesiredValue: 150, bound: ["light.b"] },
  ]) {
    const html = rowsFor(
      Card.prototype._renderBound.call(ctx, {
        status: "sensor.rule_status",
        targetCompliance: null,
        ...refs,
      }),
    );
    assert.doesNotMatch(html, /[✓⚠]/);
  }
});

test("_findRuleEntities: targetCompliance from the status sensor attr, null when absent", () => {
  const ctxWith = (attributes) => ({
    _findMatchIds: () => ["sensor.rule_status"],
    hass: {
      entities: { "sensor.rule_status": { translation_key: "status" } },
      states: { "sensor.rule_status": { state: "armed", attributes } },
    },
  });
  const map = { "light.a": true, "light.b": false, "light.c": null };
  const refs = Card.prototype._findRuleEntities.call(
    ctxWith({ target_entities: ["light.a", "light.b", "light.c"], target_compliance: map }),
  );
  assert.equal(refs.status, "sensor.rule_status");
  assert.deepEqual(refs.targetCompliance, map);

  // Older backend: attribute absent → null (rows render neutral).
  const old = Card.prototype._findRuleEntities.call(
    ctxWith({ target_entities: ["light.a"] }),
  );
  assert.equal(old.status, "sensor.rule_status");
  assert.equal(old.targetCompliance, null);
});

test("JS compliance mirrors are gone from the card source", () => {
  for (const gone of [
    "_attrValuesMatch",
    "_followLooksOn",
    "_domainOnStates",
    "_targetLooksOn",
    "desiredOn ? \"on\" : \"off\"",
  ]) {
    assert.equal(cardJs.includes(gone), false, `${gone} should be deleted`);
  }
});

// --- F-050: rule resolution via device identifiers ---
// HA's display entity registry (hass.entities) carries device_id but NEVER
// config_entry_id; the rule's entry_id lives on its device's identifiers
// ["entity_guard", entry_id]. Fixtures mirror that real shape.
const displayRegistry = () => ({
  entities: {
    "sensor.kitchen_status": { device_id: "devK", platform: "entity_guard", translation_key: "status" },
    "sensor.attic_status": { device_id: "devA", platform: "entity_guard", translation_key: "status" },
    "switch.kitchen_enabled": { device_id: "devK", platform: "entity_guard", translation_key: "enabled" },
  },
  devices: {
    devK: { name: "Kitchen", identifiers: [["entity_guard", "entry_kitchen"]] },
    devA: { name: "Attic", identifiers: [["other", "x"], ["entity_guard", "entry_attic"]] },
  },
  states: {
    "sensor.kitchen_status": { state: "armed", attributes: { target_entities: ["light.k"] } },
    "sensor.attic_status": { state: "armed", attributes: { target_entities: ["light.a"] } },
    "switch.kitchen_enabled": { state: "on", attributes: {} },
  },
});

test("getStubConfig preselects a rule from device identifiers (no config_entry_id)", () => {
  const stub = Card.getStubConfig(displayRegistry());
  // Sorted by device name: Attic < Kitchen.
  assert.deepEqual(stub, { rule_id: "entry_attic", title: "" });
});

test("_resolveRuleId: legacy `entity:` config resolves via the anchor's device", () => {
  const hass = displayRegistry();
  const ctx = Object.assign(Object.create(Card.prototype), {
    hass,
    _config: { entity: "switch.kitchen_enabled" },
  });
  assert.equal(ctx._resolveRuleId(), "entry_kitchen");
  ctx._config = { rule_id: "explicit" };
  assert.equal(ctx._resolveRuleId(), "explicit");
  ctx._config = { entity: "switch.unknown" };
  assert.equal(ctx._resolveRuleId(), null);
});

// --- F-051: _findMatchIds cache must rebind on an entity_id rename ---
test("_findMatchIds: renamed entity_id (same registry sizes) rebinds", () => {
  const hass = displayRegistry();
  const ctx = Object.assign(Object.create(Card.prototype), {
    hass,
    _config: { rule_id: "entry_kitchen" },
    _refsCache: null,
    _refsCacheKey: null,
  });
  assert.deepEqual(ctx._findMatchIds().sort(), ["sensor.kitchen_status", "switch.kitchen_enabled"]);

  // HA pushes a NEW registry object on rename; counts are unchanged.
  const { "sensor.kitchen_status": renamed, ...rest } = hass.entities;
  ctx.hass = { ...hass, entities: { ...rest, "sensor.kitchen_rule_status": renamed } };
  assert.deepEqual(ctx._findMatchIds().sort(), ["sensor.kitchen_rule_status", "switch.kitchen_enabled"]);
});

test("_findMatchIds: unchanged registry objects reuse the cache", () => {
  const hass = displayRegistry();
  const ctx = Object.assign(Object.create(Card.prototype), {
    hass,
    _config: { rule_id: "entry_kitchen" },
    _refsCache: null,
    _refsCacheKey: null,
  });
  const first = ctx._findMatchIds();
  ctx.hass = { ...hass }; // new hass (state tick), same registry objects
  assert.equal(ctx._findMatchIds(), first);
});

// --- P-014: cooldown line must not jump back to the frozen sensor duration ---
test("_renderReason cooldown: ends present but all past → nothing, not the frozen scalar", () => {
  const now = Date.now();
  const ctx = reasonCtx({
    "sensor.s": { attributes: {} },
    "sensor.cd": { state: "300" }, // frozen at cooldown start
  });
  const out = Card.prototype._renderReason.call(
    ctx,
    {
      status: "sensor.s",
      cooldownEnds: { "light.a": new Date(now - 1000).toISOString() },
      cooldownRemaining: "sensor.cd",
    },
    "cooldown",
  );
  assert.equal(out, "");
});

// --- F-079: Unsuppress action while suppressed ---
const actionsCtx = (status, calls) =>
  Object.assign(Object.create(Card.prototype), {
    _config: { rule_id: "entry_kitchen" },
    hass: {
      states: { "sensor.s": { state: status, attributes: {} } },
      callService: async (...args) => calls.push(args),
    },
  });

test("_renderActions shows Unsuppress only while suppressed", () => {
  const refs = { status: "sensor.s" };
  const on = Card.prototype._renderActions.call(actionsCtx("suppressed", []), refs);
  assert.match(on.__html, /Unsuppress/);
  assert.match(on.__html, /Suppress 1h/);
  const off = Card.prototype._renderActions.call(actionsCtx("armed", []), refs);
  assert.doesNotMatch(off.__html, /Unsuppress/);
});

test("_unsuppress calls entity_guard.unsuppress with the resolved rule_id", async () => {
  const calls = [];
  const ctx = actionsCtx("suppressed", calls);
  await ctx._unsuppress();
  assert.deepEqual(calls, [["entity_guard", "unsuppress", { rule_id: "entry_kitchen" }]]);

  // No resolvable rule → no call (same guard as _suppress).
  const none = [];
  const ctx2 = actionsCtx("suppressed", none);
  ctx2._config = {};
  const warn = console.warn;
  console.warn = () => {};
  await ctx2._unsuppress();
  console.warn = warn;
  assert.deepEqual(none, []);
});
