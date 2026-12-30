pragma ComponentBehavior: Bound

import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model
import "util/format.js" as Format
import "components"

// Always-on desktop card for the fleet HUD. It sits on the bottom layer so
// normal windows cover it, reserves input only over the card itself, and stays
// out of the keyboard focus chain. The full dropdown panel remains the place
// for secondary sections and AI workload details.
//
// The card is the at-a-glance layer, not a compressed panel: a quiet glass
// surface, one hero hashrate, status chips that never truncate, a single AI
// summary line, and one calm row per GPU. Signal colour is still reserved for
// facts that ask for a decision (down, hot, another actor's hold, stale poll).
Item {
  id: root

  property var fleet: null
  property var targetScreen: null
  property var hostWidget: null
  property string actionError: ""
  property bool cardEnabled: true
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  property int tempWarnC: 70
  property int tempAlarmC: 80

  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property bool ready: !!root.fleet && root.fleet.initialized
  readonly property var hyprMonitor: root.targetScreen ? Hyprland.monitorFor(root.targetScreen) : null
  // Prefer the HDMI/Samsung display; fall back to the leftmost monitor when
  // no HDMI or Samsung output is connected so the card never disappears.
  readonly property bool isTargetScreen: {
    if (!root.targetScreen) return false
    var screens = Quickshell.screens || []
    var mine = root.hyprMonitor
    if (!mine) return screens.length > 0 && screens[0] === root.targetScreen
    var target = null
    var best = null
    for (var i = 0; i < screens.length; i++) {
      var monitor = Hyprland.monitorFor(screens[i])
      if (!monitor) continue
      var label = String(monitor.name || "") + " " + String(monitor.make || "") + " " + String(monitor.description || "")
      if (!target && (/^HDMI/i.test(String(monitor.name || "")) || /samsung/i.test(label))) target = monitor
      if (!best || monitor.x < best.x || (monitor.x === best.x && monitor.y < best.y)) best = monitor
    }
    var chosen = target || best
    return chosen ? chosen.name === mine.name : screens[0] === root.targetScreen
  }
  property int clockTick: 0

  Timer {
    interval: 5000
    running: window.visible
    repeat: true
    onTriggered: root.clockTick++
  }

  readonly property int okCount: root.fleet ? root.fleet.onlineCount : 0
  readonly property int pausedCount: root.fleet ? root.fleet.pausedCount : 0
  readonly property int downCount: root.fleet
    ? Math.max(0, root.fleet.configuredCount - root.fleet.onlineCount - root.fleet.pausedCount)
    : 0
  readonly property int holdCount: {
    if (!root.fleet || !root.fleet.initialized) return 0
    var n = 0
    var miners = root.fleet.miners || []
    for (var i = 0; i < miners.length; i++)
      if (String(miners[i].pausedBy || "") !== "") n++
    return n
  }

  readonly property var statusChips: {
    if (!root.ready) return []
    var out = [{ text: root.okCount + " ok", tone: "accent" }]
    if (root.pausedCount > 0) out.push({ text: root.pausedCount + " paused", tone: "paused" })
    if (root.holdCount > 0) out.push({ text: root.holdCount + " held", tone: "urgent" })
    if (root.downCount > 0) out.push({ text: root.downCount + " down", tone: "urgent" })
    return out
  }

  readonly property string pollAgeText: {
    root.clockTick
    if (!root.ready) return "—"
    if (root.fleet.refreshing) return "refreshing"
    if (root.fleet.lastUpdatedAt <= 0) return "never"
    return Format.formatAgo(root.fleet.lastUpdatedAt)
  }

  readonly property int staleAfterSec: Math.max(30, 3 * (root.fleet ? root.fleet.refreshIntervalSec : 10))
  readonly property bool pollStale: {
    root.clockTick
    if (!root.ready || root.fleet.lastUpdatedAt <= 0) return false
    return (Date.now() - root.fleet.lastUpdatedAt) / 1000 > root.staleAfterSec
  }

  readonly property string powerText: root.fleet && root.fleet.anyOnline
    ? Format.formatPower(root.fleet.totalPower)
    : (root.fleet && root.fleet.initialized ? "idle" : "")
  readonly property string baselineText: root.ready
    ? Model.fleetBaselineText(root.fleet.miners, root.fleet.totalHashrate) : ""
  readonly property bool baselineLow: root.ready
    ? Model.fleetBaselineLow(root.fleet.miners, root.fleet.totalHashrate) : false

  readonly property var gpuAlerts: root.fleet ? root.fleet.gpuAlertList : []
  readonly property string errorMessage: root.actionError !== ""
    ? root.actionError
    : (root.fleet ? String(root.fleet.lastError || "") : "")

  readonly property string aiSummaryText: {
    if (!root.ready) return ""
    var rows = root.fleet.aiRows || []
    var active = 0
    var paused = 0
    for (var i = 0; i < rows.length; i++) {
      var state = String(rows[i].state || "unknown")
      if (state === "active") active++
      else if (state === "paused" || state === "inactive") paused++
    }
    if (active === 0 && paused === 0) return ""
    var parts = [active + " active"]
    if (paused > 0) parts.push(paused + " paused")
    var work = root.fleet.inference && root.fleet.inference.workloads
    if (Array.isArray(work) && work.length > 0) {
      var shown = work.slice(0, 2).map(function(item) { return String(item) })
      parts.push(shown.join(", ") + (work.length > 2 ? " +" + (work.length - 2) : ""))
    }
    var slots = Number(root.fleet.inferenceSlots || 0) + Number(root.fleet.inferenceQueueRunning || 0)
    if (slots > 0) parts.push(slots + " busy")
    return parts.join("  ·  ")
  }

  // Live inference HUD: gateway counters rolled up by ai-fleet.py. Rates are
  // wall-clock deltas from a local snapshot history; TTFT falls back to the
  // lifetime histogram until the rolling window has samples.
  readonly property var aiInference: {
    var inf = root.fleet ? root.fleet.aiInference : null
    return inf && inf.ok !== undefined ? inf : null
  }
  readonly property bool aiInferenceVisible: root.aiInference !== null && root.aiInference.ok === true
  // Gateway 5m rollups from VictoriaMetrics (telemetry.query_url). Preferred
  // for the card HUD when present; the local rolling snapshot is the fallback.
  readonly property var aiVm: {
    var f = root.fleet ? root.fleet.aiFleet : null
    return f && f.vm ? f.vm : null
  }
  readonly property bool aiVmVisible: root.aiVm !== null && root.aiVm.ok === true
  // Direct engine /metrics rows configured under ai_fleet.engineMetrics.
  readonly property var engineRows: {
    if (root.fleet && Array.isArray(root.fleet.aiEngines) && root.fleet.aiEngines.length > 0)
      return root.fleet.aiEngines
    var f = root.fleet ? root.fleet.aiFleet : null
    return f && Array.isArray(f.engines) ? f.engines : []
  }
  readonly property string engineSummaryText: Model.engineSummary(root.engineRows)
  // Inference lane rows: gateway lanes in one normalized shape, sorted with
  // working lanes first, then urgent ones, then the rest. Miners stay in the
  // miner rows, not in the lane tiles.
  readonly property var laneRows: Model.laneRows(root.fleet ? root.fleet.aiFleet : null)
  readonly property var inferenceLanes: {
    var out = []
    var rows = root.laneRows || []
    for (var i = 0; i < rows.length; i++) out.push(rows[i])
    out.sort(function(a, b) { return root.laneRank(a) - root.laneRank(b) })
    return out
  }
  readonly property var laneSlots: Model.laneSlots(root.inferenceLanes)
  readonly property string inferenceLaneSummaryText: Model.laneSummaryText(root.inferenceLanes)
  readonly property string laneSummaryText: root.inferenceLaneSummaryText
  function laneRank(lane) {
    if (!lane) return 3
    if (lane.active === true) return 0
    if (String(lane.tone || "") === "urgent") return 1
    if (lane.available === true) return 2
    return 3
  }
  readonly property bool aiGatewayVisible: root.aiFleetText !== ""
    || root.aiInferenceVisible || root.aiVmVisible || root.laneRows.length > 0
    || root.engineRows.length > 0
  function aiInferenceRate(data) {
    if (!data) return null
    if (data.tokS !== null && data.tokS !== undefined) return Number(data.tokS)
    if (data.tokS5m !== null && data.tokS5m !== undefined) return Number(data.tokS5m)
    if (data.tokSAvg !== null && data.tokSAvg !== undefined) return Number(data.tokSAvg)
    return null
  }
  function aiInferenceRateText(data) {
    var rate = root.aiInferenceRate(data)
    if (rate === null || !isFinite(rate)) return "—"
    return Format.formatRate(rate)
  }
  function aiInferenceRateSub(data) {
    if (!data) return ""
    if (data.tokS !== null && data.tokS !== undefined && Number(data.tokSWindowSeconds || 0) > 0)
      return data.tokS5m !== null && data.tokS5m !== undefined
        ? "5m " + Format.formatRate(Number(data.tokS5m))
        : "now " + Math.round(Number(data.tokSWindowSeconds)) + "s"
    if (data.tokSAvg !== null && data.tokSAvg !== undefined) return "lifetime avg"
    return "warming up"
  }
  function aiInferenceTtftText(data) {
    var ttft = data && data.ttft ? data.ttft : ({})
    if (Number(ttft.count || 0) <= 0
        || ttft.p50Seconds === null || ttft.p50Seconds === undefined) return "—"
    return Format.formatSeconds(Number(ttft.p50Seconds)) + " / "
      + Format.formatSeconds(Number(ttft.p95Seconds))
  }
  function aiInferenceTtftSub(data) {
    var ttft = data && data.ttft ? data.ttft : ({})
    if (Number(ttft.count || 0) <= 0) return ""
    return ttft.rolling === true && Number(ttft.windowSeconds || 0) > 0
      ? "rolling " + Math.round(Number(ttft.windowSeconds)) + "s"
      : "lifetime"
  }
  function aiInferenceActive(data) {
    return data && data.active ? data.active : ({})
  }
  function aiInferenceTokens(data) {
    return data && data.tokens ? data.tokens : ({})
  }
  function aiInferenceSessionLine(data) {
    var sessions = data && Array.isArray(data.sessions) ? data.sessions : []
    var bits = []
    for (var i = 0; i < sessions.length && i < 3; i++) {
      var session = sessions[i] || ({})
      var rate = root.aiInferenceRate(session)
      var label = String(session.client || "unknown")
      if (rate !== null && isFinite(rate))
        label += " " + Format.formatRate(rate) + " tok/s"
      else
        label += " " + Format.formatTokens(Number(session.tokensOut || 0)) + " out"
      bits.push(label)
    }
    if (sessions.length > 3) bits.push("+" + (sessions.length - 3))
    return bits.join("  ·  ")
  }

  readonly property bool revenueReady: !!root.fleet && root.fleet.revenueReady
    && root.fleet.anyOnline && root.fleet.revenueError === ""
  readonly property string earningsText: root.revenueReady
    ? Format.formatFiat(root.fleet.totalDayFiat, root.fleet.revenueCurrency) + "/day" : ""

  // Gateway HUD helpers: prefer VM 5m values when VictoriaMetrics answered,
  // otherwise fall back to the local rolling snapshot so the strip stays live.
  function aiGatewayDecodeText() {
    if (root.aiVmVisible && root.aiVm.decodeTokS !== null && root.aiVm.decodeTokS !== undefined)
      return Format.formatRate(Number(root.aiVm.decodeTokS))
    return root.aiInferenceRateText(root.aiInference)
  }
  function aiGatewayDecodeSub() {
    if (root.aiVmVisible) return "VM " + String(root.aiVm.windowLabel || "5m")
    return root.aiInferenceRateSub(root.aiInference)
  }
  function aiGatewayPrefillText() {
    var value = null
    if (root.aiVmVisible && root.aiVm.prefillTokS !== null && root.aiVm.prefillTokS !== undefined)
      value = Number(root.aiVm.prefillTokS)
    else if (root.aiInference) {
      if (root.aiInference.prefillTokS !== null && root.aiInference.prefillTokS !== undefined)
        value = Number(root.aiInference.prefillTokS)
      else if (root.aiInference.prefillTokS5m !== null && root.aiInference.prefillTokS5m !== undefined)
        value = Number(root.aiInference.prefillTokS5m)
    }
    if (value === null || !isFinite(value)) return "—"
    if (value >= 1000) return (value / 1000).toFixed(value >= 10000 ? 0 : 1) + "k"
    return Format.formatRate(value)
  }
  function aiGatewayPrefillSub() {
    if (root.aiVmVisible) return "prompt · VM " + String(root.aiVm.windowLabel || "5m")
    return "prompt"
  }
  function aiGatewayTtftText() {
    if (root.aiVmVisible
        && root.aiVm.ttftP50Seconds !== null && root.aiVm.ttftP50Seconds !== undefined
        && root.aiVm.ttftP95Seconds !== null && root.aiVm.ttftP95Seconds !== undefined)
      return Format.formatSeconds(Number(root.aiVm.ttftP50Seconds)) + " / "
        + Format.formatSeconds(Number(root.aiVm.ttftP95Seconds))
    return root.aiInferenceTtftText(root.aiInference)
  }
  function aiGatewayTtftSub() {
    if (root.aiVmVisible) {
      var sub = "VM " + String(root.aiVm.windowLabel || "5m")
      if (root.aiVm.stale === true) sub += " · stale"
      return sub
    }
    return root.aiInferenceTtftSub(root.aiInference)
  }
  function aiGatewayActiveRequests() {
    if (root.aiVmVisible && root.aiVm.activeRequests !== null && root.aiVm.activeRequests !== undefined)
      return Number(root.aiVm.activeRequests)
    return Number(root.aiInferenceActive(root.aiInference).requests || 0)
  }
  function aiGatewayWaiting() {
    if (root.aiVmVisible && root.aiVm.waiting !== null && root.aiVm.waiting !== undefined)
      return Number(root.aiVm.waiting)
    return Number(root.aiInferenceActive(root.aiInference).waiting || 0)
  }
  function aiGatewayInFlightSub() {
    var waiting = root.aiGatewayWaiting()
    if (waiting > 0) return waiting + " waiting"
    return root.aiVmVisible ? "VM " + String(root.aiVm.windowLabel || "5m") : "queue clear"
  }

  // Router + lane concurrency line: the folded-in ai-infra data. Empty until
  // the first ai-fleet poll lands; never shows a stale number as current.
  readonly property string aiFleetText: {
    var f = root.fleet ? root.fleet.aiFleet : null
    var r = root.fleet && root.fleet.aiRouter ? root.fleet.aiRouter : (f ? f.router : null)
    if (!r) return ""
    var gateway = r.gateway || ({})
    var status = r.ok === true ? "ok" : "down"
    if (r.ok === true && gateway.ready === false) status = "not ready"
    else if (r.ok === true && gateway.warmed === false) status = "warming"
    var parts = [status]
    var lanes = f.lanes || []
    var healthy = 0
    for (var i = 0; i < lanes.length; i++) {
      if (lanes[i].available === true
          || (lanes[i].available === undefined && lanes[i].healthy === true)) healthy++
    }
    parts.push(healthy + "/" + lanes.length + " lanes")
    var origins = f.origins && Array.isArray(f.origins.entries) ? f.origins.entries : []
    if (f.origins && f.origins.ok === true && origins.length > 0)
      parts.push(origins.length + " source" + (origins.length === 1 ? "" : "s"))
    var activeOrigins = f.origins && Array.isArray(f.origins.active) ? f.origins.active : []
    if (f.origins && f.origins.ok === true && activeOrigins.length > 0) {
      var topActive = activeOrigins[0] || ({})
      var activeText = String(topActive.label || topActive.clientIp || "")
      if (activeText !== "") parts.push("active " + activeText)
    }
    return parts.join("  ·  ")
  }

  // Click through from the card to the panel for the deeper shelves (gateway
  // facts, engine detail, lane drill-down, origins).
  function openPanel() {
    if (root.hostWidget && typeof root.hostWidget.togglePanel === "function")
      root.hostWidget.togglePanel()
  }

  // Card GPU rows open the panel already focused on the clicked machine.
  function openPanelForMiner(miner) {
    if (!root.hostWidget) return
    root.hostWidget.panelFocusMiner = miner
      ? String(miner.host || "") + "|" + String(miner.unit || miner.label || "")
      : ""
    if (typeof root.hostWidget.open === "function") root.hostWidget.open()
    else if (typeof root.hostWidget.togglePanel === "function") root.hostWidget.togglePanel()
  }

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

  function rowRank(row) {
    var miner = row ? row.miner : null
    if (!miner) return 2
    if (miner.online !== true || miner.paused === true) return 0
    var facts = Model.rowFacts(miner, row.gpu, root.tempAlarmC)
    return (facts.hot || facts.vramFull || facts.low) ? 1 : 2
  }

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

  function dataBusy(unit) {
    if (!root.fleet) return false
    return root.fleet.busyRevision >= 0 && root.fleet.isBusy(unit)
  }

  function residentForMiner(miner) {
    return Model.residentForMiner(miner, root.fleet ? root.fleet.aiRows : [])
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  PanelWindow {
    id: window

    screen: root.targetScreen
    visible: root.cardEnabled && !!root.targetScreen && root.isTargetScreen
    color: "transparent"
    anchors { top: true; bottom: true; left: true; right: true }
    mask: Region { item: card }
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.namespace: "reverb-miner-manager-card"
    WlrLayershell.layer: WlrLayer.Bottom
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

    readonly property int cardPadding: Style.spacing.popupPadding
    readonly property int edgeMargin: Style.space(20)
    readonly property real maxCardHeight: Math.max(240, height - Style.space(64))
    readonly property int statColumnWidth: Style.space(78)

    Rectangle {
      id: card

      width: Style.space(480)
      height: Math.min(window.maxCardHeight, column.implicitHeight + window.cardPadding * 2)
      anchors.left: parent.left
      anchors.leftMargin: window.edgeMargin
      anchors.verticalCenter: parent.verticalCenter
      radius: Style.cornerRadius + Style.space(10)
      color: Commons.Color.menu.background
      gradient: Gradient {
        orientation: Gradient.Vertical
        GradientStop { position: 0.0; color: root.alpha(Qt.lighter(Commons.Color.menu.background, 2.0), 0.95) }
        GradientStop { position: 0.42; color: root.alpha(Commons.Color.menu.background, 0.95) }
        GradientStop { position: 1.0; color: root.alpha(Qt.darker(Commons.Color.menu.background, 1.06), 0.96) }
      }
      border.color: root.alpha(root.foreground, 0.14)
      border.width: Math.max(1, Style.normalBorderWidth)
      clip: true

      // A quiet top light: theme accent fading out toward both corners.
      Rectangle {
        anchors.top: parent.top
        anchors.topMargin: Math.max(1, Style.normalBorderWidth)
        anchors.horizontalCenter: parent.horizontalCenter
        width: Math.max(0, parent.width - Style.space(72))
        height: Math.max(1, Style.normalBorderWidth)
        gradient: Gradient {
          orientation: Gradient.Horizontal
          GradientStop { position: 0.0; color: "transparent" }
          GradientStop { position: 0.5; color: root.alpha(root.accent, 0.55) }
          GradientStop { position: 1.0; color: "transparent" }
        }
      }

      Column {
        id: column

        x: window.cardPadding
        y: window.cardPadding
        width: card.width - window.cardPadding * 2
        spacing: Style.spacing.xl

        // ---- Header ------------------------------------------------------
        Item {
          width: parent.width
          implicitHeight: Math.max(brandRow.implicitHeight, actionRow.implicitHeight)

          Row {
            id: brandRow
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(10)

            BorderSurface {
              id: brandTile
              width: Style.space(32)
              height: width
              radius: Style.cornerRadius + Style.space(4)
              color: root.alpha(root.accent, 0.16)
              borderSpec: Border.flat(root.alpha(root.accent, 0.30), 1)

              Text {
                anchors.centerIn: parent
                text: root.hostWidget ? root.hostWidget.minerGlyph : "\u{F08B7}"
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.iconLarge
                textFormat: Text.PlainText
              }
            }

            Text {
              height: brandTile.height
              verticalAlignment: Text.AlignVCenter
              text: "GPU FLEET"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.title
              font.bold: true
              font.letterSpacing: 0.9
              textFormat: Text.PlainText
            }
          }

          Row {
            id: actionRow
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.spacing.sm

            Button {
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

            Button {
              text: "Panel"
              bordered: false
              foreground: Commons.Color.foreground
              accent: root.accent
              background: root.alpha(root.foreground, 0.055)
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.space(9)
              verticalPadding: Style.space(4)
              tooltipText: "Open the full fleet panel"
              onClicked: if (root.hostWidget) root.hostWidget.open()
            }
          }
        }

        // ---- Hero summary ------------------------------------------------
        BorderSurface {
          id: hero
          width: parent.width
          implicitHeight: heroColumn.implicitHeight + Style.space(22)
          radius: Style.cornerRadius + Style.space(6)
          color: root.alpha(root.foreground, 0.045)
          borderSpec: Border.flat(root.alpha(root.foreground, 0.07), 1)

          Column {
            id: heroColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.topMargin: Style.space(11)
            anchors.leftMargin: Style.space(13)
            anchors.rightMargin: Style.space(13)
            spacing: Style.space(9)

            Item {
              width: parent.width
              implicitHeight: Math.max(hashColumn.implicitHeight, statsRow.implicitHeight)

              Column {
                id: hashColumn
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(1)

                Text {
                  text: root.ready ? Format.formatHashrate(root.fleet.totalHashrate) : "—"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                  font.bold: true
                  textFormat: Text.PlainText
                }

                Text {
                  text: "FLEET HASHRATE"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  font.letterSpacing: 1.25
                  textFormat: Text.PlainText
                }

                Text {
                  visible: root.baselineText !== ""
                  width: Math.min(implicitWidth, Math.max(0, card.width - window.cardPadding * 2 - Style.space(214)))
                  text: root.baselineText
                  color: root.baselineLow ? root.urgent : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                  textFormat: Text.PlainText
                }
              }

              Row {
                id: statsRow
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(16)

                Column {
                  width: window.statColumnWidth
                  spacing: Style.space(1)

                  Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignRight
                    text: root.powerText !== "" ? root.powerText : "—"
                    color: root.fleet && root.fleet.anyOnline ? root.foreground : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                    font.bold: true
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                  }

                  Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignRight
                    text: "POWER"
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                    font.letterSpacing: 1.15
                    textFormat: Text.PlainText
                  }
                }

                Column {
                  width: window.statColumnWidth
                  spacing: Style.space(1)

                  Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignRight
                    text: root.pollAgeText
                    color: root.pollStale ? root.urgent
                      : (root.ready && root.fleet.refreshing ? root.accent : root.foreground)
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                    font.bold: true
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                  }

                  Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignRight
                    text: "POLL"
                    color: root.pollStale ? root.urgent : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                    font.letterSpacing: 1.15
                    textFormat: Text.PlainText
                  }
                }
              }
            }

            Item {
              width: parent.width
              implicitHeight: Style.space(20)

              Row {
                id: chipsRow
                visible: root.ready
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(6)

                Repeater {
                  model: root.statusChips

                  BorderSurface {
                    id: chip
                    required property var modelData

                    readonly property color tone: modelData.tone === "accent"
                      ? root.accent
                      : (modelData.tone === "paused" ? Commons.Color.muted : root.urgent)
                    readonly property color labelColor: modelData.tone === "paused"
                      ? root.dim
                      : (modelData.tone === "urgent" ? root.urgent : root.foreground)

                    width: chipContent.implicitWidth + Style.space(16)
                    height: Style.space(20)
                    radius: height / 2
                    color: root.alpha(tone, 0.12)
                    borderSpec: Border.none()

                    Row {
                      id: chipContent
                      anchors.centerIn: parent
                      spacing: Style.space(5)

                      Item {
                        width: Style.space(5)
                        height: Style.space(20)

                        Rectangle {
                          anchors.centerIn: parent
                          width: Style.space(5)
                          height: width
                          radius: width / 2
                          color: chip.tone
                        }
                      }

                      Text {
                        height: Style.space(20)
                        verticalAlignment: Text.AlignVCenter
                        text: String(chip.modelData.text || "")
                        color: chip.labelColor
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                        textFormat: Text.PlainText
                      }
                    }
                  }
                }
              }

              Row {
                visible: root.earningsText !== ""
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(6)

                Text {
                  height: Style.space(20)
                  verticalAlignment: Text.AlignVCenter
                  text: "EST. DAY"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  font.letterSpacing: 1.15
                  textFormat: Text.PlainText
                }

                Text {
                  height: Style.space(20)
                  verticalAlignment: Text.AlignVCenter
                  text: root.earningsText
                  color: root.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  font.bold: true
                  textFormat: Text.PlainText
                }
              }

              Text {
                visible: !root.ready
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: "waiting for first poll"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                textFormat: Text.PlainText
              }
            }
          }
        }

        // ---- Errors and alerts -------------------------------------------
        ErrorBanner {
          visible: root.errorMessage !== ""
          width: parent.width
          message: root.errorMessage
          urgent: root.urgent
          foreground: root.foreground
          fontFamily: root.fontFamily
        }

        BorderSurface {
          visible: root.gpuAlerts.length > 0
          width: parent.width
          implicitHeight: alertColumn.implicitHeight + Style.space(16)
          radius: Style.cornerRadius + Style.space(4)
          color: root.alpha(root.urgent, 0.08)
          borderSpec: Border.flat(root.alpha(root.urgent, 0.25), 1)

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

        // ---- AI summary ---------------------------------------------------
        BorderSurface {
          visible: root.aiSummaryText !== ""
          width: parent.width
          implicitHeight: aiRow.implicitHeight + Style.space(14)
          radius: Style.cornerRadius + Style.space(4)
          color: root.alpha(root.foreground, 0.032)
          borderSpec: Border.none()

          Item {
            id: aiRow
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(10)
            implicitHeight: Math.max(aiTag.implicitHeight, aiText.implicitHeight)

            BorderSurface {
              id: aiTag
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              width: aiTagLabel.implicitWidth + Style.space(10)
              height: aiTagLabel.implicitHeight + Style.space(4)
              radius: Style.cornerRadius
              color: root.alpha(root.accent, 0.16)
              borderSpec: Border.none()

              Text {
                id: aiTagLabel
                anchors.centerIn: parent
                text: "AI"
                color: root.accent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                textFormat: Text.PlainText
              }
            }

            Text {
              id: aiText
              anchors.left: aiTag.right
              anchors.leftMargin: Style.space(8)
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              text: root.aiSummaryText
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
              textFormat: Text.PlainText
            }
          }
        }

        // ---- Gateway: VM stats and true lane availability/activity --------
        BorderSurface {
          visible: root.aiGatewayVisible
          width: parent.width
          implicitHeight: gatewayColumn.implicitHeight + Style.space(14)
          radius: Style.cornerRadius + Style.space(4)
          color: root.alpha(root.foreground, 0.032)
          borderSpec: Border.none()

          Column {
            id: gatewayColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(10)
            spacing: Style.space(7)

            Item {
              id: gatewayHeader
              visible: root.aiFleetText !== "" || root.aiVm !== null
              width: parent.width
              implicitHeight: Math.max(gatewayTag.implicitHeight, gatewayText.implicitHeight, vmBadge.implicitHeight)

              MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton
                cursorShape: Qt.PointingHandCursor
                onClicked: root.openPanel()
              }

              BorderSurface {
                id: gatewayTag
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: gatewayTagLabel.implicitWidth + Style.space(10)
                height: gatewayTagLabel.implicitHeight + Style.space(4)
                radius: Style.cornerRadius
                color: root.alpha(root.accent, 0.16)
                borderSpec: Border.none()

                Text {
                  id: gatewayTagLabel
                  anchors.centerIn: parent
                  text: root.aiFleetText !== "" ? "GATEWAY" : "LANES"
                  color: root.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  textFormat: Text.PlainText
                }
              }

              BorderSurface {
                id: vmBadge
                visible: root.aiVm !== null
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: vmBadgeLabel.implicitWidth + Style.space(10)
                height: vmBadgeLabel.implicitHeight + Style.space(3)
                radius: height / 2
                readonly property color vmBadgeTone: root.aiVmVisible
                  ? (root.aiVm.stale === true ? root.urgent : root.accent)
                  : root.dim
                color: root.alpha(vmBadge.vmBadgeTone, 0.12)
                borderSpec: root.aiVmVisible && root.aiVm.stale === true
                  ? Border.flat(root.alpha(root.urgent, 0.28), 1)
                  : Border.none()

                Text {
                  id: vmBadgeLabel
                  anchors.centerIn: parent
                  text: root.aiVmVisible
                    ? ("VM " + String(root.aiVm.windowLabel || "5m") + (root.aiVm.stale === true ? " stale" : ""))
                    : "VM off"
                  color: vmBadge.vmBadgeTone
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  textFormat: Text.PlainText
                }
              }

              Text {
                id: gatewayText
                anchors.left: gatewayTag.right
                anchors.leftMargin: Style.space(8)
                anchors.right: vmBadge.visible ? vmBadge.left : parent.right
                anchors.rightMargin: vmBadge.visible ? Style.space(6) : 0
                anchors.verticalCenter: parent.verticalCenter
                text: root.aiFleetText
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }
            }

            Item {
              visible: root.aiVmVisible || root.aiInferenceVisible
              width: parent.width
              implicitHeight: gatewayHudRow.implicitHeight

              Row {
                id: gatewayHudRow
                width: parent.width
                spacing: 0
                readonly property real cellWidth: Math.max(0, Math.floor((width - 3) / 4))

                StatCell {
                  width: gatewayHudRow.cellWidth
                  label: "Decode tok/s"
                  value: root.aiGatewayDecodeText()
                  sub: root.aiGatewayDecodeSub()
                  foreground: root.foreground
                  valueColor: root.accent
                  fontFamily: root.fontFamily
                }

                Rectangle {
                  width: 1
                  height: Style.space(26)
                  anchors.verticalCenter: parent.verticalCenter
                  color: root.alpha(root.foreground, 0.07)
                }

                StatCell {
                  width: gatewayHudRow.cellWidth
                  label: "Prefill tok/s"
                  value: root.aiGatewayPrefillText()
                  sub: root.aiGatewayPrefillSub()
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Rectangle {
                  width: 1
                  height: Style.space(26)
                  anchors.verticalCenter: parent.verticalCenter
                  color: root.alpha(root.foreground, 0.07)
                }

                StatCell {
                  width: gatewayHudRow.cellWidth
                  label: "TTFT p50 / p95"
                  value: root.aiGatewayTtftText()
                  sub: root.aiGatewayTtftSub()
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Rectangle {
                  width: 1
                  height: Style.space(26)
                  anchors.verticalCenter: parent.verticalCenter
                  color: root.alpha(root.foreground, 0.07)
                }

                StatCell {
                  width: gatewayHudRow.cellWidth
                  label: "In flight"
                  value: String(root.aiGatewayActiveRequests())
                  sub: root.aiGatewayInFlightSub()
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }
              }
            }

            Text {
              visible: root.aiInferenceVisible && root.aiInferenceSessionLine(root.aiInference) !== ""
              width: parent.width
              text: root.aiInferenceSessionLine(root.aiInference)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
              textFormat: Text.PlainText
            }

            SectionLabel {
              visible: root.inferenceLanes.length > 0
              width: parent.width
              text: "Inference lanes"
              rightText: root.inferenceLaneSummaryText
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Flow {
              id: inferenceFlow
              visible: root.inferenceLanes.length > 0
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                // Index-keyed so live updates change chip values in place
                // instead of rebuilding every delegate.
                model: root.laneSlots.length

                LaneChip {
                  required property int index
                  readonly property var slot: root.laneSlots[index] || ({})

                  width: slot.full === true
                    ? inferenceFlow.width
                    : Math.max(0, Math.floor((inferenceFlow.width - inferenceFlow.spacing) / 2))
                  layout: String(slot.layout || "compact")
                  lane: slot.lane
                  foreground: root.foreground
                  urgent: root.urgent
                  fontFamily: root.fontFamily
                }
              }
            }

            SectionLabel {
              visible: root.engineRows.length > 0
              width: parent.width
              text: root.engineRows.length === 1 ? "Inference engine" : "Inference engines"
              rightText: root.engineSummaryText
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Column {
              id: engineColumn
              visible: root.engineRows.length > 0
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                // Index-keyed: the engine card updates in place every live
                // tick without losing its hover state or restarting effects.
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
        }

        // ---- Rows ---------------------------------------------------------
        Text {
          visible: root.ready && root.errorMessage === "" && root.rows.length === 0
          width: parent.width
          topPadding: Style.space(14)
          bottomPadding: Style.space(14)
          text: "No miners configured."
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          horizontalAlignment: Text.AlignHCenter
          textFormat: Text.PlainText
        }

        Column {
          id: rowsColumn
          visible: root.rows.length > 0
          width: parent.width
          spacing: Style.space(6)

          Repeater {
            model: root.rows

            Item {
              id: rowItem
              required property var modelData

              width: rowsColumn.width
              implicitHeight: desktopRow.implicitHeight

              // Click the row background to open the panel on this GPU. The
              // row controls consume their own clicks first.
              MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton
                cursorShape: Qt.PointingHandCursor
                onClicked: root.openPanelForMiner(rowItem.modelData.miner)
              }

              DesktopRow {
                id: desktopRow
                    width: rowsColumn.width
                miner: rowItem.modelData.miner
                gpu: rowItem.modelData.gpu
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
                tempWarnC: root.tempWarnC
                tempAlarmC: root.tempAlarmC
                busy: root.dataBusy(rowItem.modelData.miner ? rowItem.modelData.miner.unit : "")
                pausedBy: rowItem.modelData.miner ? String(rowItem.modelData.miner.pausedBy || "") : ""
                pausedReason: rowItem.modelData.miner ? String(rowItem.modelData.miner.pausedReason || "") : ""
                pausedSince: rowItem.modelData.miner ? String(rowItem.modelData.miner.pausedSince || "") : ""
                companion: root.residentForMiner(rowItem.modelData.miner)
                fleet: root.fleet
                onToggleRequested: if (root.fleet && rowItem.modelData.miner) root.fleet.toggle(rowItem.modelData.miner)
                onLlmLoadRequested: if (root.fleet && rowItem.modelData.miner) root.fleet.llmLoad(rowItem.modelData.miner)
                onLlmUnloadRequested: if (root.fleet && rowItem.modelData.miner) root.fleet.llmUnload(rowItem.modelData.miner)
              }
            }
          }
        }
      }
    }
  }
}
