// Node tests for the inference lane view model in Model.js: slot layout,
// rank order, load ratio, normalization and summary text.
// Run with: node --test tests/model_lanes.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(join(here, "..", "Model.js"), "utf8");
const Model = vm.createContext({ Date });
vm.runInContext(source, Model, { filename: "Model.js" });

// Values built inside the vm realm have their own Array/Object prototypes,
// so deepStrictEqual needs plain host-realm copies.
function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

function lane(overrides = {}) {
  return {
    id: "inference:lane",
    name: "lane",
    kind: "inference",
    kindLabel: "INF",
    host: "",
    source: "",
    tier: "",
    available: true,
    state: "idle",
    stateLabel: "idle",
    tone: "muted",
    active: false,
    activity: {},
    detailText: "",
    models: [],
    concurrency: 0,
    raw: {},
    tooltip: "",
    ...overrides
  };
}

function active(name, overrides = {}) {
  return lane({
    name,
    id: "inference:" + name,
    state: "active",
    stateLabel: "active",
    tone: "accent",
    active: true,
    ...overrides
  });
}

function down(name, overrides = {}) {
  return lane({
    name,
    id: "inference:" + name,
    state: "down",
    stateLabel: "down",
    tone: "urgent",
    available: false,
    ...overrides
  });
}

test("laneSlots returns an empty list for empty or missing input", () => {
  assert.deepEqual(plain(Model.laneSlots([])), []);
  assert.deepEqual(plain(Model.laneSlots(null)), []);
  assert.deepEqual(plain(Model.laneSlots(undefined)), []);
});

test("laneSlots gives every active lane a full-width wide slot first", () => {
  const idle = lane({ name: "idle" });
  const busy = active("busy");
  const slots = plain(Model.laneSlots([idle, busy]));
  assert.equal(slots.length, 2);
  assert.equal(slots[0].lane.name, "busy");
  assert.equal(slots[0].layout, "wide");
  assert.equal(slots[0].full, true);
  assert.equal(slots[1].lane.name, "idle");
  assert.equal(slots[1].layout, "wide");
  assert.equal(slots[1].full, true);
});

test("laneSlots pairs idle and down lanes as compact half-width chips", () => {
  const slots = plain(Model.laneSlots([lane({ name: "a" }), lane({ name: "b" })]));
  assert.deepEqual(slots.map((s) => [s.lane.name, s.layout, s.full]), [
    ["a", "compact", false],
    ["b", "compact", false]
  ]);
});

test("laneSlots promotes an odd trailing lane to a wide full-width chip", () => {
  const slots = plain(Model.laneSlots([lane({ name: "a" }), lane({ name: "b" }), lane({ name: "c" })]));
  assert.deepEqual(slots.map((s) => [s.lane.name, s.layout, s.full]), [
    ["a", "compact", false],
    ["b", "compact", false],
    ["c", "wide", true]
  ]);
});

test("laneSlots ranks active, then urgent, then available, then the rest", () => {
  const slots = plain(Model.laneSlots([
    lane({ name: "unknown", available: null, tone: "muted" }),
    lane({ name: "ready", available: true, tone: "muted" }),
    down("fail"),
    active("busy"),
    lane({ name: "unknown2", available: null, tone: "muted" })
  ]));
  assert.deepEqual(slots.map((s) => s.lane.name), ["busy", "fail", "ready", "unknown", "unknown2"]);
  assert.equal(slots[0].layout, "wide");
  assert.equal(slots[0].full, true);
  // Four remaining lanes pair up as two compact rows.
  assert.deepEqual(slots.slice(1).map((s) => [s.layout, s.full]), [
    ["compact", false],
    ["compact", false],
    ["compact", false],
    ["compact", false]
  ]);
});

test("laneSlots keeps input order inside one rank", () => {
  const slots = plain(Model.laneSlots([down("first"), down("second"), down("third")]));
  assert.deepEqual(slots.map((s) => s.lane.name), ["first", "second", "third"]);
  assert.deepEqual(slots.map((s) => s.layout), ["compact", "compact", "wide"]);
});

test("laneSlots skips empty entries", () => {
  const slots = plain(Model.laneSlots([null, lane({ name: "only" }), undefined]));
  assert.equal(slots.length, 1);
  assert.equal(slots[0].lane.name, "only");
  assert.equal(slots[0].layout, "wide");
  assert.equal(slots[0].full, true);
});

test("laneRank orders active, urgent, available and the rest", () => {
  assert.equal(Model.laneRank(active("x")), 0);
  assert.equal(Model.laneRank(lane({ tone: "urgent", available: false })), 1);
  assert.equal(Model.laneRank(lane({ tone: "muted", available: true })), 2);
  assert.equal(Model.laneRank(lane({ tone: "muted", available: null })), 3);
  assert.equal(Model.laneRank(null), 3);
});

test("laneLoad is the in-flight seat ratio when concurrency is known", () => {
  assert.equal(Model.laneLoad(active("x", { concurrency: 8, activity: { inFlight: 2 } })), 0.25);
  assert.equal(Model.laneLoad(active("x", { concurrency: 4, activity: { inFlight: 9 } })), 1);
  assert.equal(Model.laneLoad(active("x", { concurrency: 4, activity: { inFlight: 0 } })), 0);
});

test("laneLoad falls back to a full bar for live throughput without concurrency", () => {
  assert.equal(Model.laneLoad(active("x", { activity: { tokS: 12 } })), 1);
  assert.equal(Model.laneLoad(active("x", { activity: { prefillTokS: 800 } })), 1);
  assert.equal(Model.laneLoad(active("x")), 1);
  assert.equal(Model.laneLoad(lane({ state: "idle", activity: {} })), 0);
});

test("laneLoad is zero for down and offline lanes", () => {
  assert.equal(Model.laneLoad(down("x", { concurrency: 4, activity: { inFlight: 3 } })), 0);
  assert.equal(Model.laneLoad(lane({
    state: "offline", available: false, concurrency: 4, activity: { inFlight: 3 }
  })), 0);
});

test("inferenceLanes normalizes raw lanes and drops unnamed rows", () => {
  const rows = Model.inferenceLanes({
    lanes: [
      { name: "", state: "idle" },
      {
        label: "qwen4", state: "active", available: true, tier: "qwen4", concurrency: 8,
        activity: { inFlight: 3, tokS: 55, prefillTokS: 5060, reqPerMin: 4, errPerMin: 0.2 }
      },
      { label: "down-lane", state: "down", healthy: false },
      { label: "quiet", state: "idle" }
    ]
  });
  assert.equal(rows.length, 3);
  assert.equal(rows[0].kindLabel, "INF");
  assert.equal(rows[0].tier, "qwen4");
  assert.equal(rows[0].stateLabel, "active");
  assert.equal(rows[0].active, true);
  assert.equal(rows[0].tone, "accent");
  assert.equal(rows[0].available, true);
  assert.equal(rows[0].detailText, "55.0 tok/s · prefill 5.06k");
  assert.equal(rows[1].available, false);
  assert.equal(rows[1].tone, "urgent");
  assert.equal(rows[1].detailText, "health check failed");
  assert.equal(rows[2].available, true);
  assert.equal(rows[2].tone, "muted");
  assert.equal(rows[2].stateLabel, "idle");
});

test("inferenceLanes leaves availability unknown when the state is unknown", () => {
  const rows = Model.inferenceLanes([{ label: "mystery", state: "unknown" }]);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].available, null);
  assert.equal(rows[0].tone, "muted");
  assert.equal(rows[0].detailText, "no health probe");
});

test("laneSummaryText counts available, active and alert lanes", () => {
  assert.equal(Model.laneSummaryText([]), "");
  const one = Model.laneSummaryText([active("a"), down("b"), lane({ name: "c" })]);
  assert.equal(one, "2 available  ·  1 active  ·  1 alert");
  const two = Model.laneSummaryText([active("a"), down("b"), down("c")]);
  assert.equal(two, "1 available  ·  1 active  ·  2 alerts");
});

test("fleetBaseline sums the bands of online miners only", () => {
  const miners = [
    { online: true, baseline: { min: 60, max: 68 } },
    { online: true, baseline: { min: 90, max: 105 } },
    { online: false, baseline: { min: 30, max: 34 } },
    { online: true, baseline: { min: 0, max: 0 } },
    { online: true }
  ]
  assert.deepEqual(plain(Model.fleetBaseline(miners)), { min: 150, max: 173, miners: 2 })
  assert.equal(Model.fleetBaseline([]), null)
  assert.equal(Model.fleetBaseline([{ online: false, baseline: { min: 60, max: 68 } }]), null)
})

test("fleetBaselineText compares the fleet reading with the band top", () => {
  const miners = [
    { online: true, baseline: { min: 60, max: 68 } },
    { online: true, baseline: { min: 90, max: 105 } }
  ]
  assert.equal(Model.fleetBaselineText(miners, 165e12), "95% of expected  ·  150–173")
  assert.equal(Model.fleetBaselineText(miners, 0), "")
  assert.equal(Model.fleetBaselineText([], 165e12), "")
})

test("fleetBaselineLow turns urgent below 75% of the band top", () => {
  const miners = [{ online: true, baseline: { min: 60, max: 68 } }]
  assert.equal(Model.fleetBaselineLow(miners, 51e12), false)
  assert.equal(Model.fleetBaselineLow(miners, 50e12), true)
  assert.equal(Model.fleetBaselineLow(miners, 0), false)
})

test("laneRequestMatches matches by upstream first, then by model", () => {
  const laneA = lane({ name: "qwen4-zephyr", models: ["qwen4-coder"] })
  assert.equal(Model.laneRequestMatches(laneA, { upstream: "qwen4-zephyr", model: "other" }), true)
  assert.equal(Model.laneRequestMatches(laneA, { upstream: "other", model: "qwen4-coder" }), true)
  assert.equal(Model.laneRequestMatches(laneA, { upstream: "", model: "qwen4-coder" }), true)
  assert.equal(Model.laneRequestMatches(laneA, { upstream: "other", model: "else" }), false)
  assert.equal(Model.laneRequestMatches(laneA, null), false)
})

test("laneRequests keeps only the lane's calls, newest first and capped", () => {
  const laneA = lane({ name: "a" })
  const requests = [
    { upstream: "a", epochMs: 1000, model: "m1" },
    { upstream: "b", epochMs: 2000, model: "m2" },
    { upstream: "a", epochMs: 3000, model: "m3" },
    { upstream: "a", epochMs: 2500, model: "m4" },
    { upstream: "a", epochMs: 1500, model: "m5" },
    { upstream: "a", epochMs: 500, model: "m6" }
  ]
  assert.deepEqual(plain(Model.laneRequests(laneA, requests, 3).map(r => r.epochMs)), [3000, 2500, 1500])
  assert.deepEqual(plain(Model.laneRequests(laneA, requests, 2).map(r => r.epochMs)), [3000, 2500])
  assert.deepEqual(plain(Model.laneRequests(laneA, null, 3)), [])
})

test("engineSummary counts engines and slots for any engine count", () => {
  assert.equal(Model.engineSummary([]), "")
  assert.equal(Model.engineSummary([{ ok: true, live: { running: 3, parallel: 8 } }]),
    "1 engine  ·  3/8 slots")
  assert.equal(Model.engineSummary([
    { ok: true, live: { running: 3, parallel: 8 } },
    { ok: true, live: { running: 0, parallel: 1 } },
    { ok: false }
  ]), "2/3 up  ·  3/9 slots")
  assert.equal(Model.engineSummary([{ ok: true, live: {} }, { ok: true, live: {} }]),
    "2 engines")
})

test("modeLabelForCard returns ai, miner or hybrid", () => {
  assert.equal(Model.modeLabelForCard(null), "")
  assert.equal(Model.modeLabelForCard({}), "")
  assert.equal(Model.modeLabelForCard({ aiRows: [{ state: "active" }] }), "ai")
  assert.equal(Model.modeLabelForCard({ aiInference: { any: true } }), "ai")
  assert.equal(Model.modeLabelForCard({ aiEngines: [{ ok: true }] }), "ai")
  assert.equal(Model.modeLabelForCard({ miners: [{ online: true, paused: false }] }), "miner")
  assert.equal(
    Model.modeLabelForCard({ aiRows: [{ state: "active" }], miners: [{ online: true, paused: false }] }),
    "hybrid")
  assert.equal(
    Model.modeLabelForCard({ aiRows: [{ state: "active" }], miners: [{ online: false, paused: true }] }),
    "ai")
  assert.equal(
    Model.modeLabelForCard({ aiRows: [{ state: "active" }], miners: [{ online: true, paused: false }, { online: false, paused: true }] }),
    "hybrid")
})
