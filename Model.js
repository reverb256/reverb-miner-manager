// Mining-specific logic: thresholds, baselines, health assessment, and the
// miner -> GPU pairing the panel rows are built from.
// Pure JS — import in QML via "import 'Model.js' as Model".

// Health thresholds (from gpu-mining-operations skill).
var thresholds = {
  temp: { warn: 65, alarm: 72 },
  efficiency: { warn: 95, critical: 80 },
  invalidShares: { warn: 1, critical: 5 },
  lastShareMin: { warn: 10, critical: 60 },
  fan: { warn: 50, alarm: 75 }
}

// Expected PRL hashrate bands (TH/s at each card's power cap) are DATA, not
// view logic: fleet.py declares `baseline` next to each miner's port and
// powerLimit, and poll.py puts it on every row. This module used to key a
// hardcoded name->band table; it went stale twice (the v2.x skill table and
// a later re-cap) and made healthy cards read as faults. Do not recreate it
// here — resolveBand accepts the row itself or an explicit {min,max}.
function resolveBand(value) {
  if (!value) return null
  var band = (typeof value === "object" && value.baseline !== undefined)
    ? value.baseline : value
  if (!band || typeof band !== "object") return null
  var min = Number(band.min)
  var max = Number(band.max)
  if (!isFinite(min) || !isFinite(max) || min <= 0 || max < min) return null
  return { min: min, max: max }
}

// A card under three quarters of its expected peak is the failure the skill
// describes (power-capped clocks, or a second app time-slicing the card).
var lowFraction = 0.75

function assessHealth(record) {
  var issues = []
  if (!record.online) {
    return { status: "offline", issues: ["Unit not running"] }
  }
  var temp = Number(record.temp || 0)
  if (temp >= thresholds.temp.alarm) {
    issues.push("Temp critical: " + temp + "°C")
  } else if (temp >= thresholds.temp.warn) {
    issues.push("Temp warning: " + temp + "°C")
  }
  var eff = Number(record.efficiency || 100)
  if (eff < thresholds.efficiency.critical) {
    issues.push("Efficiency critical: " + eff + "%")
  } else if (eff < thresholds.efficiency.warn) {
    issues.push("Efficiency low: " + eff + "%")
  }
  var inv = Number(record.invalidShares || 0)
  if (inv > thresholds.invalidShares.critical) {
    issues.push("Invalid shares high: " + inv)
  } else if (inv > thresholds.invalidShares.warn) {
    issues.push("Invalid shares: " + inv)
  }
  var fan = Number(record.fan || 0)
  if (fan >= thresholds.fan.alarm) {
    issues.push("Fan high: " + fan + "%")
  } else if (fan >= thresholds.fan.warn) {
    issues.push("Fan elevated: " + fan + "%")
  }
  return {
    status: issues.length === 0 ? "healthy" : "warning",
    issues: issues
  }
}

function baselineCheck(row, hashrate) {
  var band = resolveBand(row)
  if (!band) return null
  var hr = Number(hashrate || 0)
  if (hr < band.min * 0.5) return "critical"
  if (hr < band.min * 0.8) return "warning"
  return "normal"
}

// The row's band, or null when this miner has no measured expectation.
function baselineFor(row) {
  return resolveBand(row)
}

// Hashrate as a fraction of the row's expected peak (0..1). -1 when there is
// no band or no reading, so callers hide the meter instead of drawing an
// empty one that reads as a stopped miner.
function baselineRatio(row, hashrate) {
  var band = resolveBand(row)
  if (!band) return -1
  var hr = Number(hashrate || 0)
  if (!isFinite(hr) || hr <= 0) return -1
  return Math.max(0, Math.min(1, hr / (band.max * 1e12)))
}

// Below the low band the card is not merely "a bit slow": meter and number
// turn urgent.
function baselineLow(row, hashrate) {
  var ratio = baselineRatio(row, hashrate)
  return ratio >= 0 && ratio < lowFraction
}

function baselineText(row) {
  var band = resolveBand(row)
  if (!band) return ""
  return band.min + "-" + band.max + " TH/s expected"
}

// ---------------------------------------------------------------- GPU view
// The GPU fleet alerts: heat and VRAM pressure only. Power is normally
// pinned at the limit on a mining card — alerting on it would mark every
// healthy miner as a problem. Temperature alerts fire at the ALARM
// threshold only: a mining card sits near the warm threshold by design, and
// a warn-tier bar alert on every rig is noise, not signal (the reader still
// sees warn-level temps coloured in the panel rows). A GPU whose temp sensor
// is flagged unreliable (fleet.py gpu_notes; alpha's 3090 EVGA hybrid) is
// skipped for temp entirely.

function gpuShortName(name) {
  return String(name || "").replace(/^NVIDIA GeForce /, "")
}

function gpuIssues(gpus, warnC, alarmC) {
  var out = []
  var list = gpus || []
  for (var i = 0; i < list.length; i++) {
    var gpu = list[i]
    var label = String(gpu.host || "?") + " " + gpuShortName(gpu.name)
    var tempReliable = !gpu.reliable || gpu.reliable.temp !== false
    var temp = Number(gpu.temp || 0)
    if (tempReliable && temp > 0 && temp >= alarmC)
      out.push(label + " · " + temp.toFixed(0) + "°C (hot)")
    var total = Number(gpu.vramTotal || 0)
    var used = Number(gpu.vramUsed || 0)
    if (total > 0 && used / total >= 0.97)
      out.push(label + " · VRAM " + Math.round(100 * used / total) + "% full")
  }
  return out
}

// ---------------------------------------------------------------- AI rows
// The AI section's rows carry the same managed / desired / paused contract
// as the miner rows (poll.py build_ai_rows). The one panel-side derivation
// is the SWITCH OFFER: a workload row may offer switching to a sibling
// variant of the same GPU (one card, two models — starting one is meant to
// stop the other). The offer shows while switching would CHANGE something:
// a row whose sibling is already the desired-up variant offers nothing (the
// sibling's own row carries the way back). Unknown state (no apiserver
// answered) hides every control, the same rule the miner rows follow.

function findRowById(rows, id) {
  var list = rows || []
  for (var i = 0; i < list.length; i++) {
    if (list[i] && String(list[i].id || "") === String(id)) return list[i]
  }
  return null
}

function switchOffer(row, rows) {
  if (!row || !row.switchSiblings || row.switchSiblings.length === 0) return null
  if (String(row.state || "") === "unknown") return null
  for (var i = 0; i < row.switchSiblings.length; i++) {
    var sibling = findRowById(rows, row.switchSiblings[i])
    if (!sibling) continue
    if (Number(sibling.desired || 0) > 0 && Number(row.desired || 0) === 0) continue
    return sibling
  }
  return null
}

// The switch chip's label: the target variant's short name (fallback: its id).
function switchLabel(workload) {
  if (!workload) return ""
  var variant = String(workload.variant || "")
  return variant !== "" ? variant : String(workload.id || "")
}

// 'active' · 'paused' · 'inactive' · 'unknown' — the locked vocabulary.
// A paused row is stated by the user's intent (spec.replicas == 0), never
// inferred from "not running"; unknown means nobody could be asked.
function aiStateLabel(workload) {
  if (!workload) return ""
  var state = String(workload.state || "")
  if (state === "active" || state === "paused" || state === "inactive" || state === "unknown")
    return state
  return "unknown"
}

// Broker audit vocabulary (`event`, not `action`) -> plain English for the
// collapsed Pause history section. The poller already supplies `eventLabel`
// for inferred rows; this is only the display fallback and a name for the
// raw event code.
function historyEventLabel(event) {
  var name = String(event || "")
  var labels = {
    pause: "paused for inference",
    hold: "held",
    preempt: "paused (preempted)",
    release: "released",
    "force-release": "released (forced)",
    resume: "resumed",
    "hold-expired": "hold expired",
    borrow: "borrowed",
    "borrow-yield": "yielded",
    "borrow-refused": "borrow refused",
    "watchdog-sweep": "watchdog sweep"
  }
  return labels[name] || name
}

// -------------------------------------------------- miner <-> GPU pairing
// One peakminer instance drives one GPU (the fleet definition enforces the
// dedup), so every miner row can carry its card's own readings. Matching is
// by host + model, and each card is claimed exactly once: gamma runs two
// identical RTX 4060s beside the moved 3060 Ti, so index-free matching would
// collapse the 4060s onto one card and the second miner would lose its GPU
// facts.

function normalizeName(value) {
  return String(value || "")
    .replace(/^NVIDIA GeForce /, "")
    .replace(/^NVIDIA /, "")
    
    .replace(/[^a-zA-Z0-9 ]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase()
}

function gpuKey(gpu) {
  if (!gpu) return ""
  if (gpu.uuid) return String(gpu.uuid)
  return String(gpu.host || "") + ":" + String(gpu.index)
}

// The resolved facts one row shows — and the exception test the panel's
// ordering sorts by, so the row's colouring and the sort can never disagree.
// The card's own sensor is the independent measurement and wins when the
// record carries one and is not flagged unreliable (peakminer builds report
// null power, and alpha's hybrid 3090 has no trustworthy die sensor); the
// miner's own reading is the fallback, and a missing reading stays missing
// rather than becoming a zero that reads as a stopped miner.
function rowFacts(miner, gpu, alarmC) {
  var online = !!miner && miner.online === true
  var tempReliable = !gpu || !gpu.reliable || gpu.reliable.temp !== false
  var gpuTemp = gpu ? Number(gpu.temp || 0) : 0
  var temp = (gpuTemp > 0 && tempReliable) ? gpuTemp : Number((miner && miner.temp) || 0)
  var gpuPower = gpu ? Number(gpu.power || 0) : 0
  var power = gpuPower > 0 ? gpuPower : Number((miner && miner.power) || 0)
  var vramTotal = gpu ? Number(gpu.vramTotal || 0) : 0
  var shortName = gpu && gpu.shortName ? String(gpu.shortName) : gpuShortName(miner ? miner.label : "")
  var hashrate = Number((miner && miner.hashrate) || 0)
  var alarm = Number(alarmC || 0)
  return {
    online: online,
    tempReliable: tempReliable,
    temp: temp,
    power: power,
    vramTotal: vramTotal,
    vramRatio: vramTotal > 0 ? Number(gpu.vramUsed || 0) / vramTotal : -1,
    shortName: shortName,
    hashrate: hashrate,
    ratio: online ? baselineRatio(miner, hashrate) : -1,
    low: online && baselineLow(miner, hashrate),
    hot: online && tempReliable && alarm > 0 && temp >= alarm,
    vramFull: vramTotal > 0 && Number(gpu.vramUsed || 0) / vramTotal >= 0.97
  }
}

// The GPU record a miner drives: exact model match first, then a token
// overlap (the poller labels a stopped miner from the fleet file, the card
// names itself), skipping cards already claimed by an earlier row. Returns
// null when the host reports no such card — the row then renders the miner's
// own numbers and hides the GPU-only facts.
function matchGpu(miner, gpus, claimed) {
  if (!miner) return null
  var list = gpus || []
  var host = String(miner.host || "")
  var want = normalizeName(miner.label)
  var wanted = want.split(" ").filter(function(part) { return part !== "" })
  var fallback = null
  for (var i = 0; i < list.length; i++) {
    var gpu = list[i]
    if (!gpu || String(gpu.host || "") !== host) continue
    var key = gpuKey(gpu)
    if (claimed && claimed[key] === true) continue
    var have = normalizeName(gpu.name)
    if (want !== "" && have === want) return gpu
    var haveTokens = have.split(" ")
    var overlap = 0
    for (var w = 0; w < wanted.length; w++)
      if (haveTokens.indexOf(wanted[w]) >= 0) overlap++
    if (wanted.length > 0 && overlap >= Math.min(2, wanted.length) && fallback === null)
      fallback = gpu
  }
  return fallback
}
// ---------------------------------------------------------------- lanes
// One normalized shape for every inference lane the card, panel and bar show.
// Availability and activity stay separate: an active lane is still available,
// and a failed health probe stays visible as down instead of disappearing.
// Miners are not lanes — they stay in the miner rows.

var laneKindLabels = { inference: "INF" }

function laneKindLabel(kind) {
  var key = String(kind || "")
  if (laneKindLabels[key]) return laneKindLabels[key]
  if (key === "") return "LANE"
  return key.slice(0, 3).toUpperCase()
}

function laneStateLabel(state) {
  var s = String(state || "unknown")
  if (s === "active" || s === "idle" || s === "down" || s === "offline") return s
  return "unknown"
}

function laneTone(state, available) {
  var s = String(state || "")
  if (s === "active") return "accent"
  if (s === "idle" || s === "unknown") return "muted"
  if (s === "down" || s === "offline") return "urgent"
  if (available === true) return "accent"
  if (available === false) return "urgent"
  return "muted"
}

// How busy an inference lane is right now, 0..1: in-flight seats over
// concurrency, or a live throughput reading when concurrency is unknown.
// Down/offline lanes never report load.
function laneLoad(lane) {
  if (!lane) return 0
  var state = String(lane.state || "")
  if (state === "down" || state === "offline") return 0
  var act = lane.activity && typeof lane.activity === "object" ? lane.activity : ({})
  var concurrency = Number(lane.concurrency || 0)
  var inFlight = Number(act.inFlight || 0)
  if (concurrency > 0) return Math.max(0, Math.min(1, inFlight / concurrency))
  if (Number(act.tokS || 0) > 0 || Number(act.prefillTokS || 0) > 0) return 1
  if (lane.active === true) return 1
  return 0
}

function shortRate(value) {
  var rate = Number(value)
  if (!isFinite(rate) || rate < 0) return "—"
  if (rate === 0) return "0"
  if (rate >= 1000) return (rate / 1000).toFixed(2) + "k"
  if (rate >= 100) return rate.toFixed(0)
  if (rate >= 1) return rate.toFixed(1)
  return rate.toFixed(2)
}

function shortHashrate(value) {
  var rate = Number(value)
  if (!isFinite(rate) || rate <= 0) return "0 H/s"
  var units = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s"]
  var tier = 0
  while (rate >= 1000 && tier < units.length - 1) {
    rate /= 1000
    tier++
  }
  return rate.toFixed(rate < 10 ? 2 : (rate < 100 ? 1 : 0)) + " " + units[tier]
}

function laneActivityParts(lane) {
  var act = lane && lane.activity && typeof lane.activity === "object" ? lane.activity : ({})
  var parts = []
  var hashrate = Number(act.hashrate || 0)
  if (isFinite(hashrate) && hashrate > 0) parts.push(shortHashrate(hashrate))
  var share = Number(act.shareRatePerHour || 0)
  if (isFinite(share) && share > 0) parts.push(Math.round(share) + " sh/h")
  var tokS = Number(act.tokS || 0)
  if (isFinite(tokS) && tokS > 0) parts.push(shortRate(tokS) + " tok/s")
  var prefill = Number(act.prefillTokS || 0)
  if (isFinite(prefill) && prefill > 0) parts.push("prefill " + shortRate(prefill))
  var inFlight = Number(act.inFlight || 0)
  if (isFinite(inFlight) && inFlight > 0) parts.push(inFlight + " in flight")
  var reqMin = Number(act.reqPerMin || 0)
  if (isFinite(reqMin) && reqMin > 0) parts.push(shortRate(reqMin) + " req/min")
  var errMin = Number(act.errPerMin || 0)
  if (isFinite(errMin) && errMin > 0) parts.push(shortRate(errMin) + " err/min")
  return parts
}

function inferenceLaneDetail(row) {
  var parts = laneActivityParts(row)
  if (parts.length === 0) {
    if (row.state === "idle") return "ready"
    if (row.state === "down") return "health check failed"
    if (row.state === "unknown") return "no health probe"
    if (row.available === false) return "unavailable"
    return ""
  }
  if (parts.length > 2) return parts.slice(0, 2).join(" · ")
  return parts.join(" · ")
}

function laneTooltip(row) {
  var lines = []
  var head = row.kindLabel + "  " + row.name
  if (row.host !== "") head += "  ·  " + row.host
  lines.push(head)
  var avail = row.available === true ? "available"
    : (row.available === false ? "unavailable" : "availability unknown")
  lines.push("state " + row.stateLabel + "  ·  " + avail)
  var meta = []
  if (row.tier !== "") meta.push("tier " + row.tier)
  if (row.source !== "") meta.push("via " + row.source)
  if (meta.length > 0) lines.push(meta.join("  ·  "))
  if (row.models.length > 0) lines.push("models " + row.models.join(", "))
  if (row.concurrency > 0) lines.push("concurrency " + row.concurrency)
  var parts = laneActivityParts(row)
  if (parts.length > 0) lines.push(parts.join("  ·  "))
  var act = row.activity || ({})
  if (act.lastStatus !== null && act.lastStatus !== undefined) {
    var last = "last status " + Number(act.lastStatus)
    var at = Number(act.lastRequestAt || 0)
    if (at > 0) {
      var age = Math.max(0, Math.round((Date.now() - at) / 1000))
      last += "  ·  " + (age < 90 ? age + "s ago" : Math.round(age / 60) + "m ago")
    }
    lines.push(last)
  }
  if (row.raw && String(row.raw.error || "") !== "") lines.push("error " + String(row.raw.error))
  return lines.join("\n")
}

function normalizeLane(raw, fallbackKind) {
  var src = raw && typeof raw === "object" ? raw : ({})
  var kind = String(src.kind || fallbackKind || "inference")
  var state = String(src.state || "unknown")
  var available = src.available
  if (available === undefined || available === null) {
    if (src.healthy === true) available = true
    else if (src.healthy === false) available = false
    else if (state === "active" || state === "idle") available = true
    else if (state === "down" || state === "offline") available = false
    else available = null
  } else {
    available = !!available
  }
  var act = src.activity && typeof src.activity === "object" ? src.activity : ({})
  var active = act.active === true || state === "active"
  var name = String(src.label || src.name || src.id || "")
  var row = {
    id: String(src.id || (kind + ":" + name)),
    name: name,
    kind: kind,
    kindLabel: String(src.kindLabel || laneKindLabel(kind)),
    host: String(src.host || ""),
    source: String(src.source || ""),
    tier: String(src.tier || ""),
    available: available,
    state: state,
    stateLabel: String(src.stateLabel || laneStateLabel(state)),
    tone: String(src.tone || laneTone(state, available)),
    active: active,
    activity: act,
    detailText: "",
    models: Array.isArray(src.models) ? src.models : [],
    concurrency: Number(src.concurrency || 0),
    raw: src
  }
  row.detailText = String(src.detailText || src.detail || "")
  if (row.detailText === "") row.detailText = inferenceLaneDetail(row)
  row.tooltip = src.tooltip ? String(src.tooltip) : laneTooltip(row)
  return row
}

function inferenceLanes(aiFleet) {
  var list = Array.isArray(aiFleet) ? aiFleet
    : (aiFleet && Array.isArray(aiFleet.lanes) ? aiFleet.lanes : [])
  var out = []
  for (var i = 0; i < list.length; i++) {
    var raw = list[i]
    if (!raw) continue
    var name = String(raw.label || raw.name || raw.id || "")
    if (name === "") continue
    out.push(normalizeLane(raw, "inference"))
  }
  return out
}

// The AI workload resident on a miner's GPU: exact broker id first, then a
// kind/model match on the same host and card. Shared by the card row and the
// panel miner row so both agree on which AI work is holding the GPU.
function residentForMiner(miner, aiRows) {
  if (!miner) return null
  var rows = aiRows || []
  if (rows.length === 0) return null
  var want = String(miner.brokerResident || "")
  if (want !== "") {
    for (var i = 0; i < rows.length; i++)
      if (String(rows[i].id || "") === want) return rows[i]
  }
  var card = gpuShortName(String(miner.label || ""))
  for (var j = 0; j < rows.length; j++) {
    var row = rows[j]
    if (String(row.kind || "") !== "llm") continue
    if (String(row.host || "") !== String(miner.host || "")) continue
    if (card !== "" && String(row.gpu || "") !== card) continue
    if (String(row.state || "") === "active") return row
  }
  return null
}

// Lane list for every view: inference gateway lanes only. Miners stay in
// the miner rows; a GPU that mines or hosts an AI workload is not an
// inference lane.
function laneRows(aiFleet) {
  return inferenceLanes(aiFleet)
}

function laneSummary(lanes) {
  var list = lanes || []
  var available = 0
  var active = 0
  var alert = 0
  for (var i = 0; i < list.length; i++) {
    if (list[i].available === true) available++
    if (list[i].active === true) active++
    if (String(list[i].tone || "") === "urgent") alert++
  }
  return { total: list.length, available: available, active: active, alert: alert }
}

function laneSummaryText(lanes) {
  var counts = laneSummary(lanes)
  if (counts.total === 0) return ""
  var parts = [counts.available + " available", counts.active + " active"]
  if (counts.alert > 0) parts.push(counts.alert + " alert" + (counts.alert === 1 ? "" : "s"))
  return parts.join("  ·  ")
}


// Lane chip layout: busy lanes take a full-width wide chip; the rest pair up
// as compact chips, with a lone or odd trailing chip spanning the row. Active
// lanes come first, then urgent ones, then available, then the rest.
function laneRank(lane) {
  if (!lane) return 3
  if (lane.active === true) return 0
  if (String(lane.tone || "") === "urgent") return 1
  if (lane.available === true) return 2
  return 3
}

function laneSlots(lanes) {
  var list = Array.isArray(lanes) ? lanes : []
  var decorated = []
  for (var i = 0; i < list.length; i++) {
    if (!list[i]) continue
    decorated.push({ lane: list[i], rank: laneRank(list[i]), index: i })
  }
  decorated.sort(function(a, b) {
    return a.rank !== b.rank ? a.rank - b.rank : a.index - b.index
  })
  var active = []
  var rest = []
  for (var j = 0; j < decorated.length; j++) {
    if (decorated[j].lane.active === true) active.push(decorated[j].lane)
    else rest.push(decorated[j].lane)
  }
  var out = []
  for (var a = 0; a < active.length; a++)
    out.push({ lane: active[a], layout: "wide", full: true })
  for (var r = 0; r < rest.length; r++) {
    var full = rest.length === 1 || (rest.length % 2 === 1 && r === rest.length - 1)
    out.push({ lane: rest[r], layout: full ? "wide" : "compact", full: full })
  }
  return out
}


// ---------------------------------------------------------- fleet baseline
// The hero comparison: expected fleet hashrate is the sum of the baseline
// bands of the miners that are mining right now, so a paused or down rig
// never drags the expected range down and makes a healthy fleet read low. The
// ratio compares the fleet reading with the top of that band, the same
// denominator each row's baselineRatio uses (but not clamped at 1, so a fleet
// over its band reads over 100%).
function fleetBaseline(miners) {
  var list = Array.isArray(miners) ? miners : []
  var min = 0
  var max = 0
  var counted = 0
  for (var i = 0; i < list.length; i++) {
    var miner = list[i]
    if (!miner || miner.online !== true) continue
    var band = resolveBand(miner)
    if (!band) continue
    min += band.min
    max += band.max
    counted++
  }
  if (counted === 0 || max <= 0) return null
  return { min: min, max: max, miners: counted }
}

function fleetBaselineRatio(miners, hashrate) {
  var band = fleetBaseline(miners)
  if (!band) return -1
  var hr = Number(hashrate || 0)
  if (!isFinite(hr) || hr <= 0) return -1
  return Math.max(0, hr / (band.max * 1e12))
}

function fleetBaselineLow(miners, hashrate) {
  var ratio = fleetBaselineRatio(miners, hashrate)
  return ratio >= 0 && ratio < lowFraction
}

// "95% of expected  ·  150–173" — empty when there is no band or no reading,
// so the hero hides the line instead of comparing against nothing. The hero
// total above it already carries the TH/s unit, and leaving the unit off lets
// the line fit the narrower panel hero without eliding the range.
function fleetBaselineText(miners, hashrate) {
  var band = fleetBaseline(miners)
  var ratio = fleetBaselineRatio(miners, hashrate)
  if (!band || ratio < 0) return ""
  return Math.round(ratio * 100) + "% of expected  ·  " + band.min + "–" + band.max
}

// --------------------------------------------------- lane request drill-down
// Recent router calls that belong to one lane: the router's `upstream` is the
// lane name; a call that only names the model matches when the lane serves
// that model. Newest first, capped, so the detail card stays one screen tall.
function laneRequestMatches(lane, request) {
  if (!lane || !request) return false
  var upstream = String(request.upstream || "")
  if (upstream !== "" && upstream === String(lane.name || "")) return true
  var model = String(request.model || "")
  if (model === "") return false
  var models = Array.isArray(lane.models) ? lane.models : []
  for (var i = 0; i < models.length; i++)
    if (String(models[i]) === model) return true
  return false
}

function laneRequests(lane, requests, limit) {
  var list = Array.isArray(requests) ? requests : []
  var cap = Number(limit || 0) > 0 ? Number(limit) : 5
  var hits = []
  for (var i = 0; i < list.length; i++) {
    if (!laneRequestMatches(lane, list[i])) continue
    hits.push({ request: list[i], epoch: Number(list[i].epochMs || 0), index: i })
  }
  hits.sort(function(a, b) {
    return a.epoch !== b.epoch ? b.epoch - a.epoch : a.index - b.index
  })
  var out = []
  for (var j = 0; j < hits.length && j < cap; j++) out.push(hits[j].request)
  return out
}

// ------------------------------------------------------------- engine summary
// One line for the Inference engine(s) shelf: how many configured /metrics
// endpoints answered and how many slots are busy. Works for any engine count
// (one engine per GPU), so the card and the panel share the same wording.
function engineSummary(engines) {
  var rows = Array.isArray(engines) ? engines : []
  if (rows.length === 0) return ""
  var ok = 0
  var running = 0
  var parallel = 0
  for (var i = 0; i < rows.length; i++) {
    var row = rows[i]
    if (!row || row.ok !== true) continue
    ok++
    running += Number((row.live && row.live.running) || 0)
    parallel += Number((row.live && row.live.parallel) || 0)
  }
  var up = ok === rows.length
    ? rows.length + (rows.length === 1 ? " engine" : " engines")
    : ok + "/" + rows.length + " up"
  return up + (parallel > 0 ? "  ·  " + running + "/" + parallel + " slots" : "")
}

// ------------------------------------------------- desktop card mode word
// One word for the desktop card overview: "ai", "miner" or "hybrid".
// - ai: an AI source is present (aiRows / aiInference.any / aiEngines) and
//   no miner is online (miners paused or absent).
// - miner: miners only, no AI.
// - hybrid: an AI source is present and a miner is online and not paused.
function modeLabelForCard(fleet) {
  if (!fleet) return ""
  var aiRows = Array.isArray(fleet.aiRows) ? fleet.aiRows : []
  var hasAi = aiRows.length > 0
  if (!hasAi && fleet.aiInference && fleet.aiInference.any === true) hasAi = true
  if (!hasAi && Array.isArray(fleet.aiEngines) && fleet.aiEngines.length > 0) hasAi = true
  var miners = Array.isArray(fleet.miners) ? fleet.miners : []
  var hasMiner = miners.length > 0
  var minerOnline = false
  for (var i = 0; i < miners.length; i++) {
    var m = miners[i]
    if (m && m.online === true && !m.paused) { minerOnline = true; break }
  }
  if (hasAi && hasMiner && minerOnline) return "hybrid"
  if (hasAi) return "ai"
  if (hasMiner) return "miner"
  return ""
}
