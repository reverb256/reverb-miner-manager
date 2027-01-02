pragma ComponentBehavior: Bound

import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "util/format.js" as Format
import "Model.js" as Model
import "components"

// Panel content for the mining fleet: ONE pane, scrollable when content
// exceeds the screen.
//
// The fleet runs one miner per GPU, so the old layout — a "GPUs" list and a
// "Miners" list, side by side — was the same seven cards drawn twice, and it
// was taller than any screen. This version pairs each miner with its card
// (Model.matchGpu), renders one row per GPU, and keeps every secondary section
// (workloads, revenue, k8s, models on disk) to exactly one collapsed line.
// The pane fits the screen when collapsed; expanding any section grows the
// scroll range so nothing is ever off-screen. Anomalies first, colour only on
// anomalies.
//
// BarWidget.qml owns the bar button AND the Main data instance; this file is
// presentation and keyboard handling only. `data` resolves through hostWidget,
// never through this panel's own loader — that would be circular.
Panel {
  id: root

  readonly property string pluginId: "io.github.reverb256.miners"

  moduleName: pluginId
  ipcTarget: pluginId
  manageIpc: false

  property var anchorItem: null
  property var hostWidget: null
  readonly property var barIdentity: hostWidget || root

  // The fleet data, owned by the bar widget. Null until injectPanel() runs.
  readonly property var fleet: hostWidget ? hostWidget.fleet : null

  function open() { root.controller.show(); if (root.fleet) root.fleet.refresh() }
  function close() { root.controller.hide() }
  function toggle() { if (root.opened) root.close(); else root.open() }

  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function")
      return root.bar.switchPanelFrom(root.barIdentity, direction)
    return false
  }

  // Called by the bar widget when a pause/resume fails.
  function reportActionError(message) {
    root.actionError = message
    errorTimer.restart()
  }

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  readonly property int tempWarnC: Number(setting("tempWarnC", 70))
  readonly property int tempAlarmC: Number(setting("tempAlarmC", 80))

  readonly property string minerGlyph: root.hostWidget && root.hostWidget.minerGlyph
    ? String(root.hostWidget.minerGlyph)
    : "\u{F08B7}"

  readonly property bool alarming: {
    if (!root.fleet) return false
    for (var i = 0; i < root.fleet.miners.length; i++) {
      if (root.fleet.miners[i].online && Number(root.fleet.miners[i].temp || 0) >= root.tempAlarmC) return true
    }
    return false
  }

  property int cursorIndex: -1
  property bool cursorActive: false
  // The miner row the keyboard has armed for a STOP (Enter twice commits).
  property int cursorConfirmIndex: -1
  property string actionError: ""

  // Which secondary sections are open. Collapsed they cost one line each; the
  // panel is sized for the collapsed pane, so expanding is a deliberate act.
  property bool workloadsExpanded: false
  property bool aiExpanded: false
  property bool gatewayExpanded: false
  property bool inferenceLoadExpanded: false
  property bool lanesExpanded: false
  property bool engineExpanded: false
  property string selectedGpuKey: ""
  property bool strataExpanded: false
  property bool inferenceSourcesExpanded: false
  property bool revenueExpanded: false
  property bool k8sExpanded: false
  property bool modelsExpanded: false
  property bool historyExpanded: false

  // The failure stays up long enough to read, then clears itself: a panel that
  // keeps showing a stale error after the miner recovered is worse than none.
  Timer {
    id: errorTimer
    interval: 12000
    repeat: false
    onTriggered: root.actionError = ""
  }

  // The poll age has to keep counting while nothing changes — a wedged poller
  // is exactly the case where the numbers stop moving, so the age cannot be
  // derived from the poll alone. One 5 s tick while the panel is open, read by
  // every age binding (the same companion-counter idiom Main.qml uses for
  // busyUnits).
  property int clockTick: 0

  Timer {
    interval: 5000
    running: root.opened
    repeat: true
    onTriggered: root.clockTick++
  }

  function now() {
    return root.clockTick >= 0 ? Date.now() : Date.now()
  }

  onOpenedChanged: if (opened) {
    cursorActive = false
    cursorIndex = -1
    cursorConfirmIndex = -1
    clockTick++   // re-read the poll age the moment the panel opens
    // A card row click asks for one machine's detail drawer on open.
    if (root.hostWidget && String(root.hostWidget.panelFocusMiner || "") !== "") {
      root.selectedGpuKey = String(root.hostWidget.panelFocusMiner)
      root.hostWidget.panelFocusMiner = ""
    }
  }

  // Delegates reach the data object through root: inside a nested Repeater the
  // bare name resolves against the delegate's own scope. Reading busyRevision
  // keeps the binding live — a function call alone is not watchable.
  function dataBusy(unit) {
    if (!root.fleet) return false
    return root.fleet.busyRevision >= 0 && root.fleet.isBusy(unit)
  }

  function moveCursor(delta) {
    var rows = root.rows
    if (rows.length === 0) return
    cursorActive = true
    cursorConfirmIndex = -1
    cursorIndex = ((cursorIndex + delta) % rows.length + rows.length) % rows.length
  }

  // Keyboard stops follow the same rule as clicks: Enter arms the row's
  // stop, Enter again within 5 s confirms; moving or closing cancels.
  function activateCursor() {
    var rows = root.rows
    if (!cursorActive || cursorIndex < 0 || cursorIndex >= rows.length) return
    var row = rows[cursorIndex]
    if (!row || !row.miner) return
    var willStop = row.miner.managed ? !row.miner.paused : row.miner.online
    if (willStop && root.cursorConfirmIndex !== cursorIndex) {
      root.cursorConfirmIndex = cursorIndex
      cursorConfirmTimer.restart()
      return
    }
    root.cursorConfirmIndex = -1
    if (root.fleet) root.fleet.toggle(row.miner)
  }

  Timer {
    id: cursorConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.cursorConfirmIndex = -1
  }

  // ------------------------------------------------------- rows + ordering
  // Every miner paired with the card it drives. Pairing is by host + model and
  // each card is claimed once (gamma runs two identical 4060s), so the mapping
  // is stable: the same poll always produces the same pairs.
  readonly property var rows: {
    var out = []
    if (!root.fleet) return out
    var miners = root.fleet.miners || []
    var gpus = root.fleet.gpus || []
    var claimed = ({})
    for (var i = 0; i < miners.length; i++) {
      var miner = miners[i]
      var gpu = Model.matchGpu(miner, gpus, claimed)
      if (gpu) claimed[Model.gpuKey(gpu)] = true
      out.push({ miner: miner, gpu: gpu })
    }
    return root.sortedRows(out)
  }

  // 0 = not mining (paused / inactive / unknown), 1 = mining but breaching a
  // threshold, 2 = nominal. The exception rows go first.
  function rowRank(row) {
    var miner = row ? row.miner : null
    if (!miner) return 2
    if (miner.online !== true || miner.paused === true) return 0
    var facts = Model.rowFacts(miner, row.gpu, root.tempAlarmC)
    return (facts.hot || facts.vramFull || facts.low) ? 1 : 2
  }

  // Sorting is total (rank, then host, then card label), so an unchanged poll
  // renders an unchanged order: rows never swap places under the reader.
  function sortedRows(rows) {
    var decorated = []
    for (var i = 0; i < rows.length; i++) {
      var miner = rows[i].miner
      decorated.push({
        row: rows[i],
        rank: root.rowRank(rows[i]),
        host: miner ? String(miner.host || "") : "",
        label: miner ? String(miner.label || "") : "",
        index: i,
      })
    }
    decorated.sort(function(a, b) {
      if (a.rank !== b.rank) return a.rank - b.rank
      if (a.host !== b.host) return a.host < b.host ? -1 : 1
      if (a.label !== b.label) return a.label < b.label ? -1 : 1
      return a.index - b.index
    })
    var out = []
    for (var d = 0; d < decorated.length; d++) out.push(decorated[d].row)
    return out
  }

  // ------------------------------------------------------------- summary
  readonly property int okCount: root.fleet ? root.fleet.onlineCount : 0
  readonly property int pausedCount: root.fleet ? root.fleet.pausedCount : 0
  // A configured miner that is neither mining nor paused: the only count that
  // is a failure, so the only one that may be negative-clamped against a stale
  // poll.
  readonly property int downCount: root.fleet
    ? Math.max(0, root.fleet.configuredCount - root.fleet.onlineCount - root.fleet.pausedCount)
    : 0
  // Miners paused by another actor (borrow-art, game watch, etc.) — stranded
  // holds that need a manual start to recover. Computed from the audit ledger
  // fields on each miner row.
  readonly property int holdCount: {
    if (!root.fleet || !root.fleet.initialized) return 0
    var n = 0
    var miners = root.fleet.miners || []
    for (var i = 0; i < miners.length; i++)
      if (String(miners[i].pausedBy || "") !== "") n++
    return n
  }

  readonly property string countsText: {
    if (!root.fleet || !root.fleet.initialized) return "—"
    var text = root.okCount + " ok"
    if (root.pausedCount > 0) text += "  ·  " + root.pausedCount + " paused"
    if (root.holdCount > 0) text += "  ·  " + root.holdCount + " held"
    if (root.downCount > 0) text += "  ·  " + root.downCount + " down"
    return text
  }

  readonly property var statusChips: {
    if (!root.fleet || !root.fleet.initialized) return []
    var out = [{ text: root.okCount + " ok", tone: "accent" }]
    if (root.pausedCount > 0) out.push({ text: root.pausedCount + " paused", tone: "paused" })
    if (root.holdCount > 0) out.push({ text: root.holdCount + " held", tone: "urgent" })
    if (root.downCount > 0) out.push({ text: root.downCount + " down", tone: "urgent" })
    return out
  }

  readonly property string pollAgeText: {
    root.clockTick
    if (!root.fleet || !root.fleet.initialized) return "—"
    if (root.fleet.refreshing) return "refreshing"
    if (root.fleet.lastUpdatedAt <= 0) return "never"
    return Format.formatAgo(root.fleet.lastUpdatedAt)
  }

  // Three missed polls (or 30 s, whichever is longer) is stale: the numbers on
  // screen are no longer a reading.
  readonly property int staleAfterSec: Math.max(30, 3 * (root.fleet ? root.fleet.refreshIntervalSec : 10))
  readonly property bool pollStale: {
    root.clockTick
    if (!root.fleet || !root.fleet.initialized || root.fleet.lastUpdatedAt <= 0) return false
    return (Date.now() - root.fleet.lastUpdatedAt) / 1000 > root.staleAfterSec
  }

  readonly property string powerText: root.fleet && root.fleet.anyOnline
    ? Format.formatPower(root.fleet.totalPower)
    : (root.fleet && root.fleet.initialized ? "idle" : "")

  readonly property var gpuAlerts: root.fleet ? root.fleet.gpuAlertList : []

  // ---- Pause/resume history -----------------------------------------------
  // The broker ledger records pauses but not the terminal resume; poll.py
  // derives TTL-expiry resumes and marks them `inferred`. Flatten the per-miner
  // trails into one newest-first list and keep the inferred flag visible so a
  // derived row is never mistaken for a broker fact.
  readonly property var historyList: {
    var out = []
    var miners = root.fleet && root.fleet.initialized ? (root.fleet.miners || []) : []
    for (var i = 0; i < miners.length; i++) {
      var trail = miners[i] && miners[i].auditTrail ? miners[i].auditTrail : []
      for (var j = 0; j < trail.length; j++) {
        var item = trail[j] || {}
        out.push({
          epochMs: Number(item.epochMs || 0),
          timeText: String(item.timeText || ""),
          eventLabel: String(item.eventLabel || item.event || ""),
          actor: String(item.actor || ""),
          reason: String(item.reason || ""),
          inferred: item.inferred === true,
          miner: String((miners[i].label || miners[i].unit || ""))
        })
      }
    }
    out.sort(function(a, b) { return b.epochMs - a.epochMs })
    return out
  }

  readonly property int historyInferredCount: {
    var n = 0
    for (var i = 0; i < root.historyList.length; i++)
      if (root.historyList[i].inferred) n++
    return n
  }

  readonly property string historySummaryText: root.historyList.length === 0 ? ""
    : root.historyList.length + " events"
      + (root.historyInferredCount > 0 ? " · " + root.historyInferredCount + " inferred" : "")

  function historyLine(entry) {
    if (!entry) return ""
    var line = entry.eventLabel
    if (entry.miner) line += " · " + entry.miner
    if (entry.reason) line += " · " + entry.reason
    if (entry.actor) line += " · " + entry.actor
    return line
  }

  // --------------------------------------------- secondary section summaries
  readonly property var llmList: root.fleet ? root.fleet.llmWorkloads : []
  readonly property var mediaList: root.fleet ? root.fleet.imageAudioWorkloads : []
  readonly property var transcodeList: root.fleet ? root.fleet.transcodeWorkloads : []

  // ---- AI section: the k3s model servers, controlled like the miners ----
  readonly property var aiList: root.fleet ? root.fleet.aiRows : []

  readonly property var aiCounts: {
    var out = { active: 0, paused: 0, inactive: 0, unknown: 0 }
    for (var i = 0; i < root.aiList.length; i++) {
      var state = String(root.aiList[i].state || "unknown")
      if (out[state] === undefined) state = "unknown"
      out[state]++
    }
    return out
  }

  readonly property string aiSummaryText: {
    if (!root.fleet || !root.fleet.initialized) return "—"
    var parts = [root.aiCounts.active + " active"]
    if (root.aiCounts.paused > 0) parts.push(root.aiCounts.paused + " paused")
    if (root.aiCounts.inactive > 0) parts.push(root.aiCounts.inactive + " inactive")
    if (root.aiCounts.unknown > 0) parts.push(root.aiCounts.unknown + " unknown")
    return parts.join("  ·  ")
  }

  // ---- Strata section: OpenAI-compatible inference endpoints -------------
  readonly property var strataList: root.fleet ? root.fleet.strataRows : []
  readonly property string strataError: root.fleet ? String(root.fleet.strataError || "") : ""

  // serving = up and as configured; mismatch = up but not as configured;
  // down = unreachable, key-rejected, or misconfigured.
  readonly property var strataCounts: {
    var out = { serving: 0, mismatch: 0, down: 0 }
    for (var i = 0; i < root.strataList.length; i++) {
      var row = root.strataList[i]
      if (String(row.state || "") !== "up") out.down++
      else if (String(row.error || "") !== "") out.mismatch++
      else out.serving++
    }
    return out
  }

  readonly property string strataSummaryText: {
    if (!root.fleet || !root.fleet.initialized) return "—"
    var parts = [root.strataCounts.serving + " serving"]
    if (root.strataCounts.mismatch > 0) parts.push(root.strataCounts.mismatch + " mismatched")
    if (root.strataCounts.down > 0) parts.push(root.strataCounts.down + " down")
    return parts.join("  ·  ")
  }

  function strataBusy(host) {
    if (!root.fleet) return false
    return root.fleet.busyRevision >= 0 && root.fleet.isBusy("strata:" + String(host))
  }

  // ---- Inference request origins ------------------------------------------
  // ai-fleet.py maps recent router /inspect metadata (never prompt text) from
  // client_ip to the pod, node, configured host, or raw IP that sent it. This
  // is the attribution the broker's "llama slot generating" pause reason lacks:
  // the collapsed line stays quiet until there is a router or an origin row,
  // and the expanded list names who caused the card to pause.
  readonly property var inferenceOriginsData: {
    var f = root.fleet ? root.fleet.aiFleet : null
    return f && f.origins ? f.origins : null
  }
  readonly property var inferenceSources: {
    var data = root.inferenceOriginsData
    return data && Array.isArray(data.entries) ? data.entries : []
  }
  readonly property var inferenceActiveOrigins: {
    var data = root.inferenceOriginsData
    return data && Array.isArray(data.active) ? data.active : []
  }
  readonly property bool inferenceSourcesVisible: {
    var f = root.fleet ? root.fleet.aiFleet : null
    if (!f || !f.origins) return false
    if (f.router && f.router.ok === true) return true
    return root.inferenceSources.length > 0 || root.inferenceActiveOrigins.length > 0
  }
  readonly property bool inferenceSourcesError: {
    var data = root.inferenceOriginsData
    return !!data && data.ok !== true
  }
  readonly property string inferenceSourcesSummary: {
    var data = root.inferenceOriginsData
    if (!data) return ""
    if (data.ok !== true)
      return "unavailable" + (String(data.error || "") !== ""
        ? "  ·  " + String(data.error) : "")
    var n = root.inferenceSources.length
    var calls = Number(data.requestCount || 0)
    var bits = []
    var activeCalls = Number(data.activeRequestCount || 0)
    if (activeCalls > 0) {
      var top = root.inferenceActiveOrigins.length > 0 ? root.inferenceActiveOrigins[0] : null
      var topLabel = top ? String(top.label || top.clientIp || "") : ""
      bits.push(activeCalls + " in flight" + (topLabel !== "" ? " (" + topLabel + ")" : ""))
    }
    bits.push(n + " source" + (n === 1 ? "" : "s"))
    bits.push(calls + " recent call" + (calls === 1 ? "" : "s"))
    return bits.join("  ·  ")
  }

  // ---- Inference load: live gateway throughput + TTFT ----------------------
  // ai-fleet.py derives rolling decode/prefill rates, TTFT percentiles and
  // per-client totals from the router's Prometheus counters. The HUD shows
  // aggregate figures first, then one dense row per gateway client (session).
  readonly property var inferenceLoadData: {
    var live = root.fleet ? root.fleet.aiInference : null
    if (live && live.ok !== undefined) return live
    var f = root.fleet ? root.fleet.aiFleet : null
    return f && f.inference ? f.inference : null
  }
  readonly property bool inferenceLoadVisible: {
    var f = root.fleet ? root.fleet.aiFleet : null
    if (!f || !f.router || f.router.ok !== true) return false
    return root.inferenceLoadData !== null
  }
  readonly property bool inferenceLoadError: {
    var data = root.inferenceLoadData
    return !!data && data.ok !== true
  }
  readonly property var inferenceSessions: {
    var data = root.inferenceLoadData
    return data && Array.isArray(data.sessions) ? data.sessions : []
  }
  function inferenceRate(data) {
    if (!data) return null
    if (data.tokS !== null && data.tokS !== undefined) return Number(data.tokS)
    if (data.tokS5m !== null && data.tokS5m !== undefined) return Number(data.tokS5m)
    if (data.tokSAvg !== null && data.tokSAvg !== undefined) return Number(data.tokSAvg)
    return null
  }
  function inferenceRateText(data) {
    var rate = root.inferenceRate(data)
    if (rate === null || !isFinite(rate)) return "—"
    return Format.formatRate(rate)
  }
  function inferenceRateWindowText(data) {
    if (!data) return ""
    if (data.tokS !== null && data.tokS !== undefined && Number(data.tokSWindowSeconds || 0) > 0)
      return "now " + Math.round(Number(data.tokSWindowSeconds)) + "s"
    if (data.tokS5m !== null && data.tokS5m !== undefined && Number(data.tokS5mWindowSeconds || 0) > 0)
      return "avg " + Math.round(Number(data.tokS5mWindowSeconds)) + "s"
    if (data.tokSAvg !== null && data.tokSAvg !== undefined) return "lifetime avg"
    return "warming up"
  }
  function inferenceDecodeSub(data) {
    var bits = []
    var windowText = root.inferenceRateWindowText(data)
    if (windowText !== "") bits.push(windowText)
    if (data && data.tokS5m !== null && data.tokS5m !== undefined
        && data.tokS !== null && data.tokS !== undefined)
      bits.push("5m " + Format.formatRate(Number(data.tokS5m)))
    return bits.join("  ·  ")
  }
  function inferenceTtftValue(data) {
    var ttft = data && data.ttft ? data.ttft : ({})
    if (Number(ttft.count || 0) <= 0
        || ttft.p50Seconds === null || ttft.p50Seconds === undefined) return "—"
    return Format.formatSeconds(Number(ttft.p50Seconds)) + " / "
      + Format.formatSeconds(Number(ttft.p95Seconds))
  }
  function inferenceTtftSub(data) {
    var ttft = data && data.ttft ? data.ttft : ({})
    if (Number(ttft.count || 0) <= 0) return "no streams yet"
    if (ttft.rolling === true && Number(ttft.windowSeconds || 0) > 0)
      return "rolling " + Math.round(Number(ttft.windowSeconds)) + "s  ·  " + Number(ttft.count) + " samples"
    return "lifetime  ·  " + Number(ttft.count) + " samples"
  }
  function inferencePrefillValue(data) {
    if (!data) return "—"
    var value = null
    if (data.prefillTokS !== null && data.prefillTokS !== undefined) value = Number(data.prefillTokS)
    else if (data.prefillTokS5m !== null && data.prefillTokS5m !== undefined) value = Number(data.prefillTokS5m)
    if (value === null || !isFinite(value)) return "—"
    if (value >= 1000) return (value / 1000).toFixed(value >= 10000 ? 0 : 1) + "k"
    return Format.formatRate(value)
  }
  function inferenceActive(data) {
    return data && data.active ? data.active : ({})
  }
  function inferenceActiveText(data) {
    return String(Number(root.inferenceActive(data).requests || 0))
  }
  function inferenceActiveSub(data) {
    var waiting = Number(root.inferenceActive(data).waiting || 0)
    return waiting > 0 ? waiting + " waiting" : "queue clear"
  }
  function inferenceTokensFooter(data) {
    var tokens = data && data.tokens ? data.tokens : ({})
    var bits = [
      Format.formatTokens(Number(tokens.input || 0)) + " in",
      Format.formatTokens(Number(tokens.output || 0)) + " out",
      Number(tokens.requests || 0) + " req"
    ]
    var sessions = data && Array.isArray(data.sessions) ? data.sessions : []
    var errors = 0
    for (var i = 0; i < sessions.length; i++) errors += Number(sessions[i].errors || 0)
    if (errors > 0) bits.push(errors + " err")
    return bits.join("  ·  ")
  }
  // ---- Gateway shelf: readiness, safety, admission, latency and policy ----
  // Everything the router reports once per poll, shown as label/value facts
  // when the shelf is expanded. Each fact is omitted when the gateway has no
  // sample rather than shown as zero, so an idle or disabled check never
  // reads as a healthy one.
  readonly property var gatewayRouter: root.fleet && root.fleet.aiRouter
    ? root.fleet.aiRouter
    : (root.fleet && root.fleet.aiFleet && root.fleet.aiFleet.router ? root.fleet.aiFleet.router : null)
  readonly property bool gatewayVisible: root.gatewayRouter !== null
  readonly property var gatewayMetrics: root.gatewayRouter && root.gatewayRouter.metrics
    ? root.gatewayRouter.metrics : ({})
  readonly property var gatewayHealth: root.gatewayRouter && root.gatewayRouter.gateway
    ? root.gatewayRouter.gateway : ({})
  readonly property string gatewaySummary: {
    var router = root.gatewayRouter
    if (!router) return ""
    var metrics = root.gatewayMetrics
    var bits = [router.ok === true ? "ok" : "down"]
    var health = root.gatewayHealth
    if (router.ok === true && health.ready === false) bits.push("not ready")
    else if (router.ok === true && health.warmed === false) bits.push("warming")
    var safeguards = metrics.safeguards || ({})
    if (Number(safeguards.flagged || 0) > 0)
      bits.push(Number(safeguards.flagged) + " safeguard flag" + (Number(safeguards.flagged) === 1 ? "" : "s"))
    var moderation = metrics.moderation || ({})
    if (Number(moderation.flagged || 0) > 0)
      bits.push(Number(moderation.flagged) + " moderation flag" + (Number(moderation.flagged) === 1 ? "" : "s"))
    var grants = Number(metrics.admissionGrants || 0)
    if (grants > 0) bits.push(grants + " grants")
    return bits.join("  ·  ")
  }
  readonly property var gatewayFacts: {
    var router = root.gatewayRouter
    if (!router || router.ok !== true) return []
    var metrics = root.gatewayMetrics
    var health = root.gatewayHealth
    var facts = []
    var readyBits = []
    readyBits.push(health.ready === true ? "ready" : (health.ready === false ? "not ready" : "ready unknown"))
    readyBits.push(health.warmed === true ? "warmed" : (health.warmed === false ? "warming" : "warmth unknown"))
    if (Number(health.upstreams || 0) > 0)
      readyBits.push(Number(health.upstreamsHealthy || 0) + "/" + Number(health.upstreams) + " upstreams healthy")
    if (Number(health.upstreamsWarm || 0) > 0)
      readyBits.push(Number(health.upstreamsWarm) + " warm")
    if (String(health.moderation || "") !== "")
      readyBits.push("moderation " + String(health.moderation))
    facts.push({ label: "Readiness", value: readyBits.join("  ·  ") })
    var safeguards = metrics.safeguards || ({})
    if (Number(safeguards.total || 0) > 0)
      facts.push({ label: "Safeguards", value: Number(safeguards.flagged || 0) + " flagged  ·  "
        + Number(safeguards.notFlagged || 0) + " clean  ·  " + Number(safeguards.total) + " checked" })
    var moderation = metrics.moderation || ({})
    if (Number(moderation.flagged || 0) > 0) {
      var cats = []
      var byCategory = moderation.byCategory || ({})
      for (var cat in byCategory) cats.push(String(cat) + " " + Number(byCategory[cat]))
      facts.push({ label: "Moderation", value: Number(moderation.flagged) + " flagged"
        + (cats.length > 0 ? "  ·  " + cats.join(", ") : "") })
    }
    var grants = Number(metrics.admissionGrants || 0)
    var waitBits = []
    if (metrics.admissionWaitP50Seconds !== null && metrics.admissionWaitP50Seconds !== undefined)
      waitBits.push("p50 " + Format.formatSeconds(Number(metrics.admissionWaitP50Seconds)))
    if (metrics.admissionWaitP95Seconds !== null && metrics.admissionWaitP95Seconds !== undefined)
      waitBits.push("p95 " + Format.formatSeconds(Number(metrics.admissionWaitP95Seconds)))
    var byPriority = metrics.admissionWaitByPriority || ({})
    for (var prio in byPriority) {
      var prow = byPriority[prio] || ({})
      if (Number(prow.count || 0) > 0 && prow.p95Seconds !== null && prow.p95Seconds !== undefined)
        waitBits.push(String(prio) + " p95 " + Format.formatSeconds(Number(prow.p95Seconds)))
    }
    if (grants > 0 || waitBits.length > 0)
      facts.push({ label: "Admission", value: (grants > 0 ? grants + " grants" : "no grants yet")
        + (waitBits.length > 0 ? "  ·  wait " + waitBits.join("  ·  ") : "") })
    var latency = metrics.latency || ({})
    for (var name in latency) {
      var lr = latency[name] || ({})
      if (Number(lr.count || 0) <= 0) continue
      facts.push({ label: "Latency " + String(name),
        value: "p50 " + Format.formatSeconds(Number(lr.p50Seconds || 0))
          + "  ·  p95 " + Format.formatSeconds(Number(lr.p95Seconds || 0))
          + "  ·  " + Number(lr.count) + " calls" })
    }
    var statuses = metrics.byStatus || ({})
    var errors = 0
    var total = Number(metrics.requestsTotal || 0)
    for (var code in statuses) {
      if (Number(code) >= 400) errors += Number(statuses[code] || 0)
    }
    if (total > 0)
      facts.push({ label: "Requests", value: Number(total) + " total"
        + (errors > 0 ? "  ·  " + Number(errors) + " errors" : "") })
    var roster = router.roster || ({})
    var policy = []
    var deny = Array.isArray(roster.denyGpus) ? roster.denyGpus : []
    if (deny.length > 0) policy.push("deny GPUs " + deny.join(", "))
    var autoChain = roster.auto && Array.isArray(roster.auto.chain) ? roster.auto.chain : []
    if (autoChain.length > 0) {
      var autoNames = []
      for (var ai = 0; ai < autoChain.length; ai++) autoNames.push(String(autoChain[ai].name || ""))
      policy.push("auto " + autoNames.join(" → "))
    }
    if (String(roster.discoveryError || "") !== "") policy.push("discovery error " + String(roster.discoveryError))
    if (policy.length > 0) facts.push({ label: "Policy", value: policy.join("  ·  ") })
    return facts
  }

  readonly property string inferenceLoadSummary: {
    var data = root.inferenceLoadData
    if (!data) return ""
    if (data.ok !== true) {
      var err = String(data.error || "metrics unavailable")
      return "unavailable" + (err !== "" ? "  ·  " + err : "")
    }
    var bits = []
    var rate = root.inferenceRate(data)
    if (rate !== null) {
      var suffix = (data.tokS === null || data.tokS === undefined) ? " avg" : ""
      bits.push(Format.formatRate(rate) + " tok/s" + suffix)
    }
    var ttft = data.ttft || ({})
    if (Number(ttft.count || 0) > 0
        && ttft.p50Seconds !== null && ttft.p50Seconds !== undefined)
      bits.push("TTFT " + Format.formatSeconds(Number(ttft.p50Seconds))
        + "/" + Format.formatSeconds(Number(ttft.p95Seconds)))
    var active = root.inferenceActive(data)
    bits.push(Number(active.requests || 0) + " active")
    if (Number(active.waiting || 0) > 0) bits.push(Number(active.waiting) + " wait")
    return bits.join("  ·  ")
  }

  // ---- Inference engine: direct /metrics detail (click to expand) --------
  readonly property var engineRows: {
    if (root.fleet && Array.isArray(root.fleet.aiEngines) && root.fleet.aiEngines.length > 0)
      return root.fleet.aiEngines
    var f = root.fleet ? root.fleet.aiFleet : null
    return f && Array.isArray(f.engines) ? f.engines : []
  }
  readonly property string engineSummaryText: Model.engineSummary(root.engineRows)

  // ---- Lanes: inference availability and activity -------------------------
  // ai-fleet.py emits inference lanes; Model.laneRows keeps one normalized
  // shape. Miners stay in the miner rows, not in the lane chips.
  readonly property var laneRows: {
    if (root.fleet && Array.isArray(root.fleet.laneRows)) return root.fleet.laneRows
    return Model.laneRows(root.fleet ? root.fleet.aiFleet : null)
  }
  readonly property string laneSummary: Model.laneSummaryText(root.laneRows)
  readonly property bool lanesVisible: root.laneRows.length > 0
  readonly property var laneSlots: Model.laneSlots(root.laneRows)
  readonly property string baselineText: root.fleet && root.fleet.initialized
    ? Model.fleetBaselineText(root.fleet.miners, root.fleet.totalHashrate) : ""
  readonly property bool baselineLow: root.fleet && root.fleet.initialized
    ? Model.fleetBaselineLow(root.fleet.miners, root.fleet.totalHashrate) : false
  readonly property bool motionOn: Style.duration(1) > 0
  readonly property real baselineRatio: root.fleet && root.fleet.initialized
    ? Model.fleetBaselineRatio(root.fleet.miners, root.fleet.totalHashrate) : -1
  readonly property string modeLabel: Model.modeLabelForCard(root.fleet)
  readonly property color modeTint: {
    if (root.modeLabel === "hybrid") return root.accent
    if (root.modeLabel === "ai") return Commons.Color.muted
    if (root.modeLabel === "miner") return root.urgent
    return root.dim
  }
  readonly property int gpuTotal: root.fleet && root.fleet.initialized
    ? Math.max(1, root.okCount + root.pausedCount + root.downCount) : 0
  readonly property var statusSegments: {
    var out = []
    if (!root.fleet || !root.fleet.initialized) return out
    if (root.okCount > 0) out.push({ tone: "accent", value: root.okCount, label: root.okCount + " ok" })
    if (root.pausedCount > 0) out.push({ tone: "paused", value: root.pausedCount, label: root.pausedCount + " paused" })
    if (root.holdCount > 0) out.push({ tone: "urgent", value: 0, label: root.holdCount + " held" })
    if (root.downCount > 0) out.push({ tone: "urgent", value: root.downCount, label: root.downCount + " down" })
    return out
  }

  // Lane drill-down: clicking a lane chip selects it (a second click closes
  // it). The detail card sits under the chip grid and never covers the chips,
  // so the reader can move between lanes without closing first.
  property string selectedLaneId: ""
  readonly property var selectedLane: Model.findRowById(root.laneRows, root.selectedLaneId)
  readonly property var inferenceRequests: {
    var data = root.inferenceOriginsData
    return data && Array.isArray(data.requests) ? data.requests : []
  }
  readonly property var selectedLaneRequests: {
    root.clockTick
    if (!root.selectedLane) return []
    return Model.laneRequests(root.selectedLane, root.inferenceRequests, 5)
  }
  function toggleLane(lane) {
    var id = lane ? String(lane.id || "") : ""
    if (id === "") return
    root.selectedLaneId = root.selectedLaneId === id ? "" : id
  }

  function gpuRowKey(miner) {
    if (!miner) return ""
    return String(miner.host || "") + "|" + String(miner.unit || miner.label || "")
  }

  function toggleGpuDetail(key) {
    if (key === "") return
    root.selectedGpuKey = root.selectedGpuKey === key ? "" : key
  }

  // Which inference engine serves this machine: explicit engine.host first,
  // then the lane/name conventions every existing entry already follows.
  function engineForMiner(miner) {
    if (!miner) return null
    var host = String(miner.host || "").toLowerCase()
    if (host === "") return null
    var rows = root.engineRows || []
    var i
    for (i = 0; i < rows.length; i++) {
      var e = rows[i]
      if (e && String(e.host || "").toLowerCase() === host) return e
    }
    for (i = 0; i < rows.length; i++) {
      var c = rows[i]
      if (!c) continue
      var name = String(c.name || "").toLowerCase()
      var lane = String(c.lane || "").toLowerCase()
      if (name.indexOf(host + "-") === 0 || lane === host
          || (lane.length > host.length && lane.slice(-(host.length + 1)) === "-" + host))
        return c
    }
    return null
  }

  function twoDigit(value) {
    return value < 10 ? "0" + value : "" + value
  }

  function inferenceClock(entry) {
    if (!entry) return ""
    var raw = String(entry.lastTimestamp || "")
    var parsed = Date.parse(raw)
    if (isNaN(parsed)) parsed = Number(entry.lastEpochMs || 0)
    if (!parsed) return ""
    var moment = new Date(parsed)
    if (isNaN(moment.getTime())) return ""
    return twoDigit(moment.getHours()) + ":" + twoDigit(moment.getMinutes())
      + ":" + twoDigit(moment.getSeconds())
  }

  function inferenceOriginHost(entry) {
    if (!entry) return ""
    var parts = []
    if (String(entry.clientIp || "") !== "") parts.push(String(entry.clientIp))
    var node = String(entry.node || "")
    if (node !== "" && node !== String(entry.label || "")) parts.push("node " + node)
    var calls = Number(entry.requests || 0)
    parts.push(calls + " call" + (calls === 1 ? "" : "s"))
    var when = root.inferenceClock(entry)
    if (when !== "") parts.push("last " + when)
    return parts.join("  ·  ")
  }

  function inferenceOriginDetail(entry) {
    if (!entry) return ""
    var parts = []
    var model = String(entry.lastModel || "")
    var upstream = String(entry.lastUpstream || "")
    if (model !== "") parts.push(model + (upstream !== "" ? " → " + upstream : ""))
    else if (upstream !== "") parts.push(upstream)
    var tools = Array.isArray(entry.lastTools) && entry.lastTools.length > 0
      ? entry.lastTools : (Array.isArray(entry.tools) ? entry.tools : [])
    if (tools.length > 0) {
      var shown = []
      for (var i = 0; i < tools.length && i < 3; i++) shown.push(String(tools[i]))
      var toolText = shown.join(", ")
      if (tools.length > 3) toolText += " +" + (tools.length - 3)
      parts.push(toolText)
    }
    return parts.join("  ·  ")
  }

  function inferenceOriginTooltip(entry) {
    if (!entry) return ""
    var lines = []
    var where = [String(entry.kind || "ip"), String(entry.clientIp || "")]
    if (String(entry.namespace || "") !== "") where.push(String(entry.namespace))
    if (String(entry.pod || "") !== "") where.push(String(entry.pod))
    if (String(entry.node || "") !== "") where.push("node " + String(entry.node))
    lines.push(where.join("  ·  "))
    lines.push("requests " + Number(entry.requests || 0)
      + "  ·  ok " + Number(entry.successes || 0)
      + "  ·  failed " + Number(entry.failures || 0))
    if (Array.isArray(entry.models) && entry.models.length > 0)
      lines.push("models: " + entry.models.join(", "))
    if (Array.isArray(entry.upstreams) && entry.upstreams.length > 0)
      lines.push("upstreams: " + entry.upstreams.join(", "))
    if (Array.isArray(entry.tools) && entry.tools.length > 0)
      lines.push("tools: " + entry.tools.join(", "))
    var last = []
    if (entry.lastStatus !== null && entry.lastStatus !== undefined)
      last.push("status " + Number(entry.lastStatus))
    if (entry.lastDurationMs !== null && entry.lastDurationMs !== undefined)
      last.push((Number(entry.lastDurationMs) / 1000).toFixed(1) + "s")
    var when = root.inferenceClock(entry)
    if (when !== "") last.push(when)
    if (last.length > 0) lines.push("last: " + last.join("  ·  "))
    return lines.join("\n")
  }

  function inferenceActiveHost(entry) {
    if (!entry) return ""
    var parts = [Number(entry.activeCount || entry.requests || 0) + " in flight"]
    var phase = String(entry.phase || "")
    if (phase !== "") parts.push(phase)
    var elapsed = entry.elapsedMs
    if (elapsed !== null && elapsed !== undefined)
      parts.push("elapsed " + (Number(elapsed) / 1000).toFixed(1) + "s")
    var upstream = String(entry.lastUpstream || "")
    if (upstream !== "") parts.push("→ " + upstream)
    return parts.join("  ·  ")
  }

  function inferenceActiveOriginTooltip(entry) {
    if (!entry) return ""
    var lines = []
    var where = [String(entry.kind || "ip"), String(entry.clientIp || "")]
    if (String(entry.namespace || "") !== "") where.push(String(entry.namespace))
    if (String(entry.pod || "") !== "") where.push(String(entry.pod))
    if (String(entry.node || "") !== "") where.push("node " + String(entry.node))
    lines.push(where.join("  ·  "))
    var state = [Number(entry.activeCount || entry.requests || 0) + " in flight"]
    var phase = String(entry.phase || "")
    if (phase !== "") state.push(phase)
    var elapsed = entry.elapsedMs
    if (elapsed !== null && elapsed !== undefined)
      state.push((Number(elapsed) / 1000).toFixed(1) + "s")
    if (entry.lastStatus !== null && entry.lastStatus !== undefined)
      state.push("status " + Number(entry.lastStatus))
    lines.push(state.join("  ·  "))
    if (Array.isArray(entry.models) && entry.models.length > 0)
      lines.push("models: " + entry.models.join(", "))
    if (Array.isArray(entry.upstreams) && entry.upstreams.length > 0)
      lines.push("upstreams: " + entry.upstreams.join(", "))
    if (Array.isArray(entry.tools) && entry.tools.length > 0)
      lines.push("tools: " + entry.tools.join(", "))
    return lines.join("\n")
  }

  function aiBusy(id) {
    if (!root.fleet) return false
    return root.fleet.busyRevision >= 0 && root.fleet.isBusy("ai:" + String(id))
  }

  // The tooltip detail for an AI row: the registry's probe record is a
  // workload record, so the same formatters the Workloads section uses
  // render it — one place for model/queue/state text.
  function aiDetailText(row) {
    var probe = row ? row.probe : null
    if (!probe) return ""
    if (String(probe.kind || "") === "llm") return root.llmDetail(probe)
    return root.mediaDetail(probe)
  }

  // The resident AI workload on this card. The broker names it
  // (`brokerResident`); fall back to the active LLM row on the same
  // host when /status was unreachable. Null on mining-only cards.
  function residentForMiner(miner) {
    if (!miner) return null
    var rows = root.aiList
    if (!rows || rows.length === 0) return null
    var want = String(miner.brokerResident || "")
    if (want !== "") {
      for (var i = 0; i < rows.length; i++)
        if (String(rows[i].id || "") === want) return rows[i]
    }
    var card = Model.gpuShortName(String(miner.label || ""))
    for (var j = 0; j < rows.length; j++) {
      var row = rows[j]
      if (String(row.kind || "") !== "llm") continue
      if (String(row.host || "") !== String(miner.host || "")) continue
      if (card !== "" && String(row.gpu || "") !== card) continue
      if (String(row.state || "") === "active") return row
    }
    return null
  }

  function workloadHealthy(workload) {
    return !!workload && (workload.health === true || workload.asleep === true)
  }

  readonly property var workloadSummary: {
    var list = root.llmList.concat(root.mediaList, root.transcodeList)
    var parts = []
    if (root.llmList.length > 0) parts.push(root.llmList.length + " LLM")
    if (root.mediaList.length > 0) parts.push(root.mediaList.length + " media")
    if (root.transcodeList.length > 0) parts.push(root.transcodeList.length + " transcode")
    var down = 0
    for (var i = 0; i < list.length; i++) if (!root.workloadHealthy(list[i])) down++
    return {
      text: parts.length > 0 ? parts.join("  ·  ") : "none",
      state: down > 0 ? down + " down" : "all ready",
      alarming: down > 0,
    }
  }

  readonly property var k8sNodes: root.fleet ? root.fleet.k8sNodes : []
  readonly property var k8sPods: root.fleet ? root.fleet.k8sPods : []
  readonly property var modelFiles: root.fleet ? root.fleet.modelFiles : []

  readonly property bool revenueReady: !!root.fleet && root.fleet.revenueReady && root.fleet.anyOnline
    && root.fleet.revenueError === ""

  // The revenue collapsed line is the whole point of the section: the $/day
  // number. The per-hour / per-month pills live in the expanded state.
  readonly property string revenueText: root.revenueReady
    ? Format.formatFiat(root.fleet.totalDayFiat, root.fleet.revenueCurrency)
      + "/day  ·  " + Format.formatCoins(root.fleet.earningsDayCoins(root.fleet.totalHashrate)) + " PRL"
    : (root.fleet && root.fleet.revenueError !== "" && root.fleet.anyOnline ? "unavailable" : "—")

  readonly property bool revenueError: !!root.fleet && root.fleet.revenueError !== "" && root.fleet.anyOnline

  function compactCount(value) {
    var n = Number(value || 0)
    if (n >= 1e9) return (n / 1e9).toFixed(1).replace(/\.0$/, "") + "B"
    if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M"
    if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k"
    return String(Math.round(n))
  }

  function llmDetail(workload) {
    if (!workload) return ""
    if (workload.health !== true && workload.error) return String(workload.error)
    var parts = []
    var models = workload.models || []
    // The row carries the live model id resolved from the endpoint. Prefer it
    // over a static label or a cached probe entry so a quant switch is shown
    // as it is, not as it was when the panel was written.
    var id = String(workload.model || "")
    if (models.length > 0 && id === "") id = String(models[0].id || "")
    if (id !== "") parts.push(id.length > 40 ? id.slice(0, 38) + "…" : id)
    if (models.length > 0) {
      var first = models[0]
      if (first.quant) parts.push(String(first.quant))
      if (first.context) parts.push("ctx " + Math.round(Number(first.context) / 1024) + "k")
      if (first.slots) parts.push("slots " + Number(first.slotsProcessing || 0) + "/" + Number(first.slots))
    }
    var loaded = Number(workload.loadedCount || 0)
    if (loaded > 1) parts.push(loaded + " loaded")
    if (Number(workload.catalogCount || 0) > 0) parts.push("catalog " + Number(workload.catalogCount))
    // vLLM (vLLM) live work: running/waiting requests, KV-cache
    // pressure, prefix-cache hit rate and cumulative token totals.
    if (workload.requestsRunning !== undefined || workload.requestsWaiting !== undefined) {
      var run = Number(workload.requestsRunning || 0)
      var wait = Number(workload.requestsWaiting || 0)
      parts.push(run + " running" + (wait > 0 ? "  ·  " + wait + " waiting" : ""))
      var kv = Number(workload.kvCacheUsage || 0)
      if (kv > 0) parts.push("KV " + Math.round(kv * 100) + "%")
      var hit = Number(workload.prefixCacheHitRate || 0)
      if (hit > 0) parts.push("cache " + Math.round(hit * 100) + "%")
      var tin = Number(workload.tokensInTotal || 0)
      var tout = Number(workload.tokensOutTotal || 0)
      if (tin > 0 || tout > 0)
        parts.push(root.compactCount(tin) + " in / " + root.compactCount(tout) + " out")
    }
    return parts.join("  ·  ")
  }

  function mediaDetail(workload) {
    if (!workload) return ""
    if (workload.type === "comfyui")
      return (workload.busy ? "busy" : "idle") + "  ·  queue "
        + Number(workload.queueRunning || 0) + "+" + Number(workload.queuePending || 0)
    if (workload.asleep === true) return "asleep (scale 0)"
    return String(workload.state || "")
  }

  function transcodeDetail(workload) {
    if (!workload) return ""
    var active = Number(workload.active || 0)
    return active > 0 ? active + " active" : "none active"
  }

  // The state pill's vocabulary is the same in all three row families
  // (MinerRow, AiRow, WorkloadRow): active / paused / down / unknown. This
  // returned "ok" and "asleep", so the workload list spoke a different
  // language from the miner and AI lists either side of it.
  function workloadState(workload) {
    if (!workload) return ""
    if (workload.asleep === true) return "paused"
    if (workload.health === true) return "active"
    return workload.state === "unknown" ? "unknown" : "down"
  }

  function k8sNodeText(node) {
    if (!node) return ""
    var parts = []
    if (node.gpuCap > 0) parts.push("nvidia.com/gpu ×" + Number(node.gpuCap))
    if (node.driCap > 0) parts.push("squat.ai/dri ×" + Number(node.driCap))
    return parts.join("  ·  ")
  }

  function k8sPodText(pod) {
    if (!pod) return ""
    var text = String(pod.ns) + "/" + String(pod.name) + "  →  " + String(pod.node)
    var resources = pod.resources || ({})
    var keys = Object.keys(resources)
    if (keys.length > 0)
      text += "  ·  " + keys.map(function(key) { return key + " ×" + resources[key] }).join(", ")
    if (pod.phase !== "Running" && pod.phase !== "") text += "  ·  " + pod.phase
    return text
  }

  readonly property var modelGroups: {
    var out = []
    if (!root.fleet) return out
    var index = ({})
    for (var i = 0; i < root.modelFiles.length; i++) {
      var file = root.modelFiles[i]
      var key = String(file.host)
      if (index[key] === undefined) {
        index[key] = out.length
        out.push({ host: key, files: [] })
      }
      out[index[key]].files.push(file)
    }
    return out
  }

  IpcHandler {
    target: root.pluginId

    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { if (root.fleet) root.fleet.refresh(); return "ok" }
  }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(430))
    // Sized to the content, capped by what the screen allows — never by a
    // height that would clip a row: there is no scrolling to recover it.
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent

      // Scrollable: vertical keys walk the miner rows (cursor always visible),
      // while the Flickable above lets the pane scroll when content is taller
      // than the screen. Expanding secondary sections grows the content and
      // the scroll range accordingly.
      onMoveRequested: function(dx, dy) {
        if (dy !== 0) root.moveCursor(dy)
      }
      onActivateRequested: root.activateCursor()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(text) {
        if ((text === "r" || text === "R") && root.fleet) root.fleet.refresh()
      }

      Flickable {
        id: columnFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: true

        Column {
          id: column
          width: parent.width
          spacing: Style.spacing.md

        // ---- Panel header: same brand rail as the desktop card ---------
        Item {
          width: parent.width
          implicitHeight: Math.max(panelBrand.implicitHeight, panelRefresh.implicitHeight)

          Row {
            id: panelBrand
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(9)

            Text {
              anchors.verticalCenter: parent.verticalCenter
              text: root.minerGlyph
              color: root.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.iconLarge
              textFormat: Text.PlainText
            }

            Text {
              anchors.verticalCenter: parent.verticalCenter
              text: "GPU FLEET"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.title
              font.bold: true
              font.letterSpacing: 0.9
              textFormat: Text.PlainText
            }

            Rectangle {
              id: panelModeChip
              visible: root.modeLabel !== ""
              anchors.verticalCenter: parent.verticalCenter
              width: panelModeText.implicitWidth + Style.space(14)
              height: Style.space(18)
              radius: height / 2
              color: root.alpha(root.modeTint, 0.14)

              Text {
                id: panelModeText
                anchors.centerIn: parent
                text: root.modeLabel.toUpperCase()
                color: root.modeTint
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 0.8
                textFormat: Text.PlainText
              }
            }
          }

          Button {
            id: panelRefresh
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: "Refresh"
            iconText: "\u{F0450}"
            iconSpinning: !!root.fleet && root.fleet.refreshing
            iconSize: Style.font.iconSmall
            bordered: false
            enabled: !!root.fleet && !root.fleet.refreshing
            opacity: root.fleet && root.fleet.refreshing ? 0.8 : (enabled ? 1 : 0.5)
            foreground: root.accent
            accent: root.accent
            background: root.alpha(root.accent, 0.10)
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            horizontalPadding: Style.space(9)
            verticalPadding: Style.space(4)
            tooltipText: "Refresh fleet"
            onClicked: if (root.fleet) root.fleet.refresh()
          }
        }

        // ---- Is the fleet fine, and is this reading current -----------
        SummaryStrip {
          width: parent.width
          totalText: root.fleet && root.fleet.initialized
            ? Format.formatHashrate(root.fleet.totalHashrate)
            : "—"
          baselineText: root.baselineText
          baselineAlarming: root.baselineLow
          baselineRatio: root.baselineRatio
          segments: root.statusSegments
          countsText: root.countsText
          chips: root.statusChips
          powerText: root.powerText
          ageText: root.pollAgeText
          earningsText: root.revenueReady
            ? Format.formatFiat(root.fleet.totalDayFiat, root.fleet.revenueCurrency) + "/day"
            : ""
          countsAlarming: root.downCount > 0 || root.holdCount > 0
          ageAlarming: root.pollStale
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
        }

        // ---- Live host power: CPU package + every GPU on the host ------
        // Values come from the host sensors (RAPL + nvidia-smi) and are
        // data-driven, so a different card count needs no QML change.
        Repeater {
          model: root.fleet && root.fleet.hostPowers ? root.fleet.hostPowers : []

          PowerStrip {
            required property var modelData

            width: column.width
            title: String(modelData.title || "")
            entries: modelData.entries || []
            foreground: root.foreground
            fontFamily: root.fontFamily
          }
        }

          // ---- Errors (poller failure or a control that did not take) -----
        // One banner for both failure modes: a stale poll or a rejected pause/
        // resume. The banner shows the newest message first so the reader sees
        // what just happened, not what happened ten polls ago.
        ErrorBanner {
          visible: (root.fleet && root.fleet.lastError !== "") || root.actionError !== ""
          width: parent.width
          message: root.actionError !== "" ? root.actionError : root.fleet.lastError
          urgent: root.urgent
          foreground: root.foreground
          fontFamily: root.fontFamily
        }

        // ---- Exceptions, above the rows --------------------------------
        // Heat and VRAM pressure across the whole fleet, including the cards
        // no miner drives (the two Navi cards on gamma, delta's). Unreliable
        // sensors are excluded upstream (Model.js gpuIssues). These are the
        // lines that must be read first, so they sit directly under the strip.
        BorderSurface {
          visible: root.gpuAlerts.length > 0
          width: parent.width
          radius: Style.cornerRadius + Style.space(4)
          color: root.alpha(root.urgent, 0.08)
          borderSpec: Border.flat(root.alpha(root.urgent, 0.25), 1)
          implicitHeight: alertColumn.implicitHeight + Style.space(16)

          Column {
            id: alertColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(10)
            spacing: Style.space(3)

            Repeater {
              model: root.gpuAlerts

              Item {
                required property var modelData

                width: alertColumn.width
                implicitHeight: alertText.implicitHeight

                Rectangle {
                  id: alertDot
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(5)
                  height: width
                  radius: width / 2
                  color: root.urgent
                }

                Text {
                  id: alertText
                  anchors.left: alertDot.right
                  anchors.leftMargin: Style.space(7)
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  text: String(modelData)
                  color: root.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                  textFormat: Text.PlainText
                }
              }
            }
          }
        }

        // No miners configured at all (a fresh install).
        Text {
          visible: root.fleet && root.fleet.initialized && root.fleet.lastError === "" && root.rows.length === 0
          width: parent.width
          topPadding: Style.space(24)
          text: "No miners configured.\nAdd them to fleet.py in this plugin's directory."
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          horizontalAlignment: Text.AlignHCenter
          wrapMode: Text.WordWrap
          textFormat: Text.PlainText
        }

        // ---- One row per GPU: card facts + mining facts ----------------
        Repeater {
          model: root.rows

          Column {
            id: gpuRowBlock
            required property var modelData
            readonly property string rowKey: String(modelData && modelData.miner
              ? (modelData.miner.host || "") + "|" + (modelData.miner.unit || modelData.miner.label || "") : "")
            readonly property bool selected: root.selectedGpuKey !== "" && root.selectedGpuKey === rowKey

            width: column.width
            spacing: Style.space(6)

            Item {
              width: parent.width
              implicitHeight: desktopRow.implicitHeight

              // Clicking the row background toggles the machine detail drawer;
              // the row's controls consume their own clicks first.
              MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton
                cursorShape: Qt.PointingHandCursor
                onClicked: root.toggleGpuDetail(gpuRowBlock.rowKey)
              }

              DesktopRow {
                id: desktopRow

              // Not parent.width: a Repeater delegate's parent is null while it
              // is being created, and the rows array is rebuilt on every poll.
              width: parent.width
              miner: gpuRowBlock.modelData.miner
              gpu: gpuRowBlock.modelData.gpu
              foreground: root.foreground
              urgent: root.urgent
              fontFamily: root.fontFamily
              tempWarnC: root.tempWarnC
              tempAlarmC: root.tempAlarmC
              busy: root.dataBusy(gpuRowBlock.modelData.miner ? gpuRowBlock.modelData.miner.unit : "")
              earningsText: root.fleet && root.fleet.revenueReady && gpuRowBlock.modelData.miner && gpuRowBlock.modelData.miner.online
                ? Format.formatFiat(root.fleet.earningsDayFiat(gpuRowBlock.modelData.miner.hashrate), root.fleet.revenueCurrency) + "/day"
                : ""
              // Who holds the pause, why, and since when — from the broker audit
              // ledger. Shown inline on the row so a stranded hold is visible at
              // a glance.
              pausedBy: gpuRowBlock.modelData.miner ? String(gpuRowBlock.modelData.miner.pausedBy || "") : ""
              pausedReason: gpuRowBlock.modelData.miner ? String(gpuRowBlock.modelData.miner.pausedReason || "") : ""
              pausedSince: gpuRowBlock.modelData.miner ? String(gpuRowBlock.modelData.miner.pausedSince || "") : ""
              companion: root.residentForMiner(gpuRowBlock.modelData.miner)
              fleet: root.fleet
              onToggleRequested: if (root.fleet && gpuRowBlock.modelData.miner) root.fleet.toggle(gpuRowBlock.modelData.miner)
              onLlmLoadRequested: if (root.fleet && gpuRowBlock.modelData.miner) root.fleet.llmLoad(gpuRowBlock.modelData.miner)
              onLlmUnloadRequested: if (root.fleet && gpuRowBlock.modelData.miner) root.fleet.llmUnload(gpuRowBlock.modelData.miner)
              onModeRequested: function(mode) { if (root.fleet && gpuRowBlock.modelData.miner) root.fleet.setMode(gpuRowBlock.modelData.miner, mode) }
            }
            }

            GpuDetail {
              visible: gpuRowBlock.selected
              width: parent.width
              miner: gpuRowBlock.modelData.miner
              gpu: gpuRowBlock.modelData.gpu
              engine: root.engineForMiner(gpuRowBlock.modelData.miner)
              companion: root.residentForMiner(gpuRowBlock.modelData.miner)
              foreground: root.foreground
              urgent: root.urgent
              fontFamily: root.fontFamily
              tempWarnC: root.tempWarnC
              tempAlarmC: root.tempAlarmC
              onCloseRequested: root.toggleGpuDetail(gpuRowBlock.rowKey)
            }
          }

        }

        SectionLabel {
          width: parent.width
          text: "AI & inference"
          foreground: root.foreground
          fontFamily: root.fontFamily
        }

        // ---- AI models: k3s model servers, controlled like the miners ----
        // One row per AI workload (llama.cpp / ComfyUI / YuE2 deployments in
        // ns mining). The checkbox is the same desired-state control the
        // miner rows carry: checked = the Deployment spec says it should
        // run; a stop arms first and commits on the second click. Rows stay
        // INDEPENDENT of the miner toggles — contention on a card is the
        // user's call. Only variants that share one GPU (switch group) get
        // the switch chip, which starts the picked variant and stops its
        // sibling in one confirmed action.
        CollapseLine {
          visible: root.aiList.length > 0
          width: parent.width
          label: "AI models"
          summaryText: root.aiSummaryText
          expanded: root.aiExpanded
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.aiExpanded = !root.aiExpanded

          // The rows sit in their own tighter column (2 px gaps, like the
          // models-on-disk list): eight compact rows at the section gap would
          // push the pane against its height cap.
          Column {
            id: aiColumn
            visible: root.aiExpanded && root.aiList.length > 0
            width: parent.width
            // Framed rows share one gap (Style.spacing.md), the same as the miner
            // rows and the workload rows; only the unframed sub-lists are
            // tighter. 2 px here made the AI section look like a different list.
            spacing: Style.spacing.md

            Repeater {
              model: root.aiList

              AiRow {
                id: aiRow
                required property var modelData

                // Not parent.width: a Repeater delegate's parent is null while
                // it is being created, and the list is rebuilt on every poll.
                width: aiColumn.width
                workload: modelData
                switchTo: Model.switchOffer(modelData, root.aiList)
                detailText: root.aiDetailText(modelData)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
                busy: root.aiBusy(modelData ? modelData.id : "")
                pendingText: root.fleet ? root.fleet.aiPending(modelData ? modelData.id : "") : ""
                onToggleRequested: if (root.fleet && modelData) root.fleet.aiToggle(modelData)
                onSwitchRequested: if (root.fleet && aiRow.switchTo)
                  root.fleet.aiSwitch(modelData, aiRow.switchTo)
              }
            }
          }
        }

        // ---- Gateway: readiness, safety, admission and policy shelf --------
        CollapseLine {
          visible: root.gatewayVisible
          width: parent.width
          label: "Gateway"
          summaryText: root.gatewaySummary
          expanded: root.gatewayExpanded
          alarming: root.gatewayRouter !== null && root.gatewayRouter.ok !== true
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.gatewayExpanded = !root.gatewayExpanded

          Column {
            id: gatewayColumn
            visible: root.gatewayVisible && root.gatewayExpanded
            width: parent.width
            spacing: Style.space(4)

            Text {
              visible: root.gatewayRouter !== null && root.gatewayRouter.ok !== true
              width: parent.width
              text: root.gatewayRouter && root.gatewayRouter.error
                ? String(root.gatewayRouter.error) : "gateway unavailable"
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              textFormat: Text.PlainText
            }

            Repeater {
              model: root.gatewayFacts

              Item {
                id: gatewayFact
                required property var modelData

                width: gatewayColumn.width
                implicitHeight: Math.max(factLabel.implicitHeight, factValue.implicitHeight)

                Text {
                  id: factLabel
                  anchors.left: parent.left
                  anchors.top: parent.top
                  width: Math.min(Style.space(150), parent.width * 0.36)
                  text: String(gatewayFact.modelData.label || "")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                  textFormat: Text.PlainText
                }

                Text {
                  id: factValue
                  anchors.left: factLabel.right
                  anchors.leftMargin: Style.space(8)
                  anchors.right: parent.right
                  anchors.top: parent.top
                  text: String(gatewayFact.modelData.value || "")
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.Wrap
                  textFormat: Text.PlainText
                }
              }
            }
          }
        }

        // ---- Inference load: live tok/s, TTFT, per-session breakdown --------
        CollapseLine {
          visible: root.inferenceLoadVisible
          width: parent.width
          label: "Inference load"
          summaryText: root.inferenceLoadSummary
          expanded: root.inferenceLoadExpanded
          alarming: root.inferenceLoadError
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.inferenceLoadExpanded = !root.inferenceLoadExpanded

          Column {
            id: inferenceLoadColumn
            visible: root.inferenceLoadVisible && root.inferenceLoadExpanded
            width: parent.width
            spacing: Style.spacing.md

            Text {
              visible: root.inferenceLoadError
              width: parent.width
              text: root.inferenceLoadData
                ? String(root.inferenceLoadData.error || "router metrics unavailable")
                : ""
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              textFormat: Text.PlainText
            }

            Column {
              id: hudColumn
          visible: !root.inferenceLoadError
          width: parent.width
              spacing: Style.space(8)

              Row {
                id: hudRow
                width: parent.width
                spacing: 0
                readonly property real cellWidth: Math.max(0, Math.floor((width - 3) / 4))

                StatCell {
                  width: hudRow.cellWidth
                  label: "Decode tok/s"
                  value: root.inferenceRateText(root.inferenceLoadData)
                  sub: root.inferenceDecodeSub(root.inferenceLoadData)
                  foreground: root.foreground
                  valueColor: root.accent
                  fontFamily: root.fontFamily
                }

                Rectangle {
                  width: 1
                  height: Style.space(26)
                  color: root.alpha(root.foreground, 0.07)
                }

                StatCell {
                  width: hudRow.cellWidth
                  label: "TTFT p50 / p95"
                  value: root.inferenceTtftValue(root.inferenceLoadData)
                  sub: root.inferenceTtftSub(root.inferenceLoadData)
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Rectangle {
                  width: 1
                  height: Style.space(26)
                  color: root.alpha(root.foreground, 0.07)
                }

                StatCell {
                  width: hudRow.cellWidth
                  label: "Prefill tok/s"
                  value: root.inferencePrefillValue(root.inferenceLoadData)
                  sub: "prompt"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Rectangle {
                  width: 1
                  height: Style.space(26)
                  color: root.alpha(root.foreground, 0.07)
                }

                StatCell {
                  width: hudRow.cellWidth
                  label: "In flight"
                  value: root.inferenceActiveText(root.inferenceLoadData)
                  sub: root.inferenceActiveSub(root.inferenceLoadData)
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }
              }

              Text {
                width: parent.width
                text: root.inferenceTokensFooter(root.inferenceLoadData)
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }
            }

            SectionLabel {
              visible: !root.inferenceLoadError
              width: parent.width
              text: "By session"
              rightText: "TTFT p50 / p95 · window"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Repeater {
              // Index-keyed: live inference ticks update a session in place
              // instead of rebuilding every row twice a second.
              model: root.inferenceLoadError ? 0 : root.inferenceSessions.length

              InferenceSessionRow {
                required property int index

                width: inferenceLoadColumn.width
                session: root.inferenceSessions[index] || ({})
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }

            Text {
              visible: !root.inferenceLoadError && root.inferenceSessions.length === 0
              width: parent.width
              text: "No sessions yet"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              textFormat: Text.PlainText
            }
          }
        }

        // ---- Lanes: inference availability + activity ----------------------
        CollapseLine {
          visible: root.lanesVisible
          width: parent.width
          label: "Lanes"
          summaryText: root.laneSummary
          expanded: root.lanesExpanded
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.lanesExpanded = !root.lanesExpanded

          Flow {
            id: lanesFlow
            visible: root.lanesVisible && root.lanesExpanded
            width: parent.width
            spacing: Style.space(6)

            Repeater {
              model: root.lanesVisible && root.lanesExpanded ? root.laneSlots.length : 0

              LaneChip {
                required property int index
                readonly property var slot: root.laneSlots[index] || ({})

                width: slot.full === true
                  ? lanesFlow.width
                  : Math.max(0, Math.floor((lanesFlow.width - lanesFlow.spacing) / 2))
                layout: String(slot.layout || "compact")
                lane: slot.lane
                interactive: true
                selected: root.selectedLaneId === String((slot.lane || ({})).id || "")
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
                onClicked: root.toggleLane(slot.lane)
              }
            }
          }

          LaneDetail {
            visible: root.lanesVisible && root.lanesExpanded && root.selectedLane !== null
            width: parent.width
            lane: root.selectedLane
            requests: root.selectedLaneRequests
            requestsAvailable: !!root.inferenceOriginsData && root.inferenceOriginsData.ok === true
            foreground: root.foreground
            urgent: root.urgent
            fontFamily: root.fontFamily
            onCloseRequested: root.selectedLaneId = ""
          }
        }

        // ---- Inference engine: direct /metrics detail, click to expand -----
        CollapseLine {
          visible: root.engineRows.length > 0
          width: parent.width
          label: "Inference engine"
          summaryText: root.engineSummaryText
          expanded: root.engineExpanded
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.engineExpanded = !root.engineExpanded

          Column {
            id: engineColumn
            visible: root.engineRows.length > 0 && root.engineExpanded
            width: parent.width
            spacing: Style.space(6)

            Repeater {
              model: root.engineRows.length

              InferenceEngineCard {
                required property int index

                width: engineColumn.width
                engine: root.engineRows[index] || null
              compact: root.engineRows.length > 1
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }
          }
        }

        // ---- Strata: OpenAI-compatible inference endpoints --------------
        // One row per configured Strata host. Status is the poller's direct
        // /v1/models probe; control goes over ssh (strata-control): start
        // runs the host's serve script through WMI so it survives the
        // disconnect, stop kills the process owning the Strata port.
        // Inference and mining share the card — the row never implies
        // exclusive GPU use.
        CollapseLine {
          visible: root.strataList.length > 0
          width: parent.width
          label: "Strata"
          summaryText: root.strataSummaryText
          expanded: root.strataExpanded
          alarming: root.strataError !== ""
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.strataExpanded = !root.strataExpanded

          Column {
            id: strataColumn
            visible: root.strataExpanded && root.strataList.length > 0
            width: parent.width
            spacing: Style.spacing.md

            Text {
              visible: root.strataError !== ""
              width: parent.width
              text: root.strataError
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              textFormat: Text.PlainText
            }

            Repeater {
              model: root.strataList

              StrataRow {
                required property var modelData
                // Not parent.width: a Repeater delegate's parent is null while
                // it is being created, and the list is rebuilt on every poll.
                width: strataColumn.width
                strata: modelData
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
                busy: root.strataBusy(modelData ? modelData.host : "")
                pendingText: root.fleet ? root.fleet.strataPending(modelData ? modelData.host : "") : ""
                onToggleRequested: if (root.fleet && modelData) root.fleet.strataToggle(modelData)
              }
            }
          }
        }

        // ---- Inference sources: who is sending the requests that pause GPUs --
        CollapseLine {
          visible: root.inferenceSourcesVisible
          width: parent.width
          label: "Inference sources"
          summaryText: root.inferenceSourcesSummary
          expanded: root.inferenceSourcesExpanded
          alarming: root.inferenceSourcesError
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.inferenceSourcesExpanded = !root.inferenceSourcesExpanded

          Column {
            id: inferenceSourcesColumn
            visible: root.inferenceSourcesExpanded && root.inferenceSourcesVisible
            width: parent.width
            spacing: Style.spacing.md

            Text {
              visible: root.inferenceSourcesError
              width: parent.width
              text: root.inferenceOriginsData
                ? String(root.inferenceOriginsData.error || "router request origins unavailable")
                : ""
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              textFormat: Text.PlainText
            }

            Text {
              visible: root.inferenceActiveOrigins.length > 0
              width: parent.width
              text: "In flight right now"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              font.weight: Font.Medium
              textFormat: Text.PlainText
            }

            Repeater {
              model: root.inferenceActiveOrigins

              WorkloadRow {
                required property var modelData

                width: inferenceSourcesColumn.width
                name: String(modelData.label || modelData.clientIp || "")
                hostText: root.inferenceActiveHost(modelData)
                stateText: String(modelData.phase || "in flight")
                stateHealthy: true
                stateDimmed: false
                detailText: root.inferenceOriginDetail(modelData)
                tooltipText: root.inferenceActiveOriginTooltip(modelData)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }

            Repeater {
              model: root.inferenceSources

              WorkloadRow {
                required property var modelData

                width: inferenceSourcesColumn.width
                name: String(modelData.label || modelData.clientIp || "")
                hostText: root.inferenceOriginHost(modelData)
                stateText: String(modelData.kind || "ip")
                stateHealthy: Number(modelData.failures || 0) === 0
                stateDimmed: false
                detailText: root.inferenceOriginDetail(modelData)
                tooltipText: root.inferenceOriginTooltip(modelData)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }

            Text {
              visible: root.inferenceSources.length === 0
                && root.inferenceActiveOrigins.length === 0
                && !root.inferenceSourcesError
              width: parent.width
              text: "No recent inference calls"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              textFormat: Text.PlainText
            }
          }

        }

        SectionLabel {
          width: parent.width
          text: "Fleet detail"
          foreground: root.foreground
          fontFamily: root.fontFamily
        }

        // ---- Estimated earnings (collapsed to one line) ----------------
        CollapseLine {
          visible: root.revenueReady || root.revenueError
          width: parent.width
          label: "Earnings"
          summaryText: root.revenueText
          expanded: root.revenueExpanded
          alarming: root.revenueError
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.revenueExpanded = !root.revenueExpanded

          Column {
            id: revenueSection
            visible: root.revenueExpanded && root.revenueReady
            width: parent.width
            spacing: Style.space(4)

            StatPill {
              width: parent.width
              label: "Est. per hour"
              value: Format.formatFiat(root.fleet.totalDayFiat / 24, root.fleet.revenueCurrency)
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            StatPill {
              width: parent.width
              label: "Est. per day"
              value: Format.formatFiat(root.fleet.totalDayFiat, root.fleet.revenueCurrency)
                + "  ·  " + Format.formatCoins(root.fleet.earningsDayCoins(root.fleet.totalHashrate)) + " PRL"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            StatPill {
              width: parent.width
              label: "Est. per month"
              value: Format.formatFiat(root.fleet.totalDayFiat * 30, root.fleet.revenueCurrency)
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Text {
              width: parent.width
              text: {
                if (!root.fleet || !root.fleet.revenueReady) return ""
                var line = "PRL " + Number(root.fleet.revenuePrice).toFixed(4) + " " + root.fleet.revenueCurrency
                if (root.fleet.xmrRevenueReady)
                  line += "  ·  XMR " + Number(root.fleet.xmrRevenuePrice).toFixed(2)
                return line + "  ·  pool rates  ·  updated " + Format.formatAgo(root.fleet.revenueUpdatedAt)
              }
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              horizontalAlignment: Text.AlignHCenter
              elide: Text.ElideRight
              textFormat: Text.PlainText
            }
          }

          Text {
            visible: root.revenueError
            width: parent.width
            text: root.fleet ? "Earnings estimate unavailable: " + root.fleet.revenueError : ""
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
          }
        }

        // ---- Pause/resume history ----------------------------------------
        // Collapsed by default: it costs one line until opened. Every row says
        // when, which card, why and who did it; inferred resumes are dimmed
        // and carry "(inferred)" in their label so they read as derived.
        CollapseLine {
          visible: root.historyList.length > 0
          width: column.width
          label: "Pause history"
          summaryText: root.historySummaryText
          expanded: root.historyExpanded
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.historyExpanded = !root.historyExpanded

          Column {
            id: historySection
            visible: root.historyExpanded && root.historyList.length > 0
            width: column.width
            spacing: Style.space(2)

            Repeater {
              model: root.historyList

              Item {
                required property var modelData

                width: historySection.width
                implicitHeight: Math.max(historyTime.implicitHeight, historyDetail.implicitHeight)

                Text {
                  id: historyTime
                  anchors.left: parent.left
                  // Unframed rows inset by the same Style.space(10) a framed row
                  // uses, so the list's text lines up with the row text above.
                  anchors.verticalCenter: parent.verticalCenter
                  text: modelData.timeText
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  textFormat: Text.PlainText
                }

                Text {
                  id: historyDetail
                  anchors.left: historyTime.right
                  anchors.right: parent.right
                  anchors.leftMargin: Style.spacing.sm
                  anchors.verticalCenter: parent.verticalCenter
                  text: root.historyLine(modelData)
                  color: modelData.inferred ? root.dim : root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                  textFormat: Text.PlainText
                }
              }
            }
          }
        }

        // ---- Workloads (collapsed to one line) -------------------------
        CollapseLine {
          visible: root.workloadSummary.text !== "none"
          width: parent.width
          label: "Workloads"
          summaryText: root.workloadSummary.text + "  ·  " + root.workloadSummary.state
          expanded: root.workloadsExpanded
          alarming: root.workloadSummary.alarming
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.workloadsExpanded = !root.workloadsExpanded

          Column {
            id: workloadSection
            visible: root.workloadsExpanded
            width: parent.width
            spacing: Style.spacing.md

            Repeater {
              model: root.llmList

              WorkloadRow {
                required property var modelData

                width: workloadSection.width
                name: String(modelData.name || "")
                hostText: String(modelData.host || "") + "  ·  " + String(modelData.type || "")
                stateText: root.workloadState(modelData)
                stateHealthy: modelData.health === true
                stateDimmed: modelData.asleep === true
                detailText: root.llmDetail(modelData)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }

            Repeater {
              model: root.mediaList

              WorkloadRow {
                required property var modelData

                width: workloadSection.width
                name: String(modelData.name || "")
                hostText: String(modelData.host || "") + "  ·  " + String(modelData.type || "")
                stateText: root.workloadState(modelData)
                stateHealthy: modelData.health === true
                stateDimmed: modelData.asleep === true
                detailText: root.mediaDetail(modelData)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }

            Repeater {
              model: root.transcodeList

              WorkloadRow {
                required property var modelData

                width: workloadSection.width
                name: String(modelData.name || "")
                hostText: String(modelData.host || "") + "  ·  VAAPI"
                stateText: root.workloadState(modelData)
                stateHealthy: modelData.health === true
                stateDimmed: false
                detailText: root.transcodeDetail(modelData)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
              }
            }
          }
        }

        // ---- K8s GPU (collapsed to one line) ---------------------------
        CollapseLine {
          visible: (root.k8sNodes.length + root.k8sPods.length) > 0
          width: parent.width
          label: "K8s GPU"
          summaryText: root.k8sNodes.length + " nodes  ·  " + root.k8sPods.length + " pods"
          expanded: root.k8sExpanded
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.k8sExpanded = !root.k8sExpanded

          Column {
            id: k8sSection
            visible: root.k8sExpanded
            width: parent.width
            // Unframed sub-lines: one rhythm with the history and model lists.
            spacing: Style.space(2)

            Repeater {
              model: root.k8sNodes

              Item {
                required property var modelData

                width: k8sSection.width
                implicitHeight: Math.max(nodeName.implicitHeight, nodeValue.implicitHeight)

                Text {
                  id: nodeName
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  text: String(modelData.name)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  textFormat: Text.PlainText
                }

                Text {
                  id: nodeValue
                  anchors.right: parent.right
                  anchors.left: nodeName.right
                  anchors.leftMargin: Style.spacing.sm
                  anchors.verticalCenter: parent.verticalCenter
                  horizontalAlignment: Text.AlignRight
                  elide: Text.ElideLeft
                  text: root.k8sNodeText(modelData)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  textFormat: Text.PlainText
                }
              }
            }

            Repeater {
              model: root.k8sPods

              Text {
                required property var modelData

                width: k8sSection.width
                // Same inset as every other row in the panel (see WorkloadRow).
                text: root.k8sPodText(modelData)
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }
            }
          }
        }

        // ---- Models on disk (collapsed to one line) --------------------
        CollapseLine {
          visible: root.modelFiles.length > 0
          width: parent.width
          label: "Models on disk"
          summaryText: (root.fleet ? root.fleet.modelsOnDisk : root.modelFiles.length)
            + " files  ·  " + (root.fleet ? root.fleet.modelsLoaded : 0) + " loaded"
          expanded: root.modelsExpanded
          foreground: root.foreground
          urgent: root.urgent
          fontFamily: root.fontFamily
          onToggled: root.modelsExpanded = !root.modelsExpanded

          Column {
            id: modelsSection
            visible: root.modelsExpanded
            width: parent.width
            spacing: Style.spacing.md

            Repeater {
              model: root.modelGroups

              Column {
                id: modelHostColumn
                required property var modelData

                width: modelsSection.width
                spacing: Style.space(2)

                SectionLabel {
                  width: modelHostColumn.width
                  text: modelData.host
                  rightText: modelData.files.length + (modelData.files.length === 1 ? " file" : " files")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Repeater {
                  model: modelData.files.slice(0, 6)

                  ModelRow {
                    required property var modelData

                    width: modelHostColumn.width
                    name: String(modelData.name || "")
                    sizeText: String(modelData.sizeText || "")
                    loaded: modelData.loaded === true
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                  }
                }

                Text {
                  width: modelHostColumn.width
                  visible: modelData.files.length > 6
                  text: "+" + (modelData.files.length - 6) + " more"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  textFormat: Text.PlainText
                }
              }
            }
          }
        }

        Text {
          width: parent.width
          text: {
            root.clockTick
            if (!root.fleet) return ""
            if (root.fleet.refreshing) return "Refreshing…"
            return "R to refresh"
          }
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          horizontalAlignment: Text.AlignHCenter
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }
      }   // close Column
    }     // close Flickable
    }     // close keyCatcher
  }       // close KeyboardPanel
}
