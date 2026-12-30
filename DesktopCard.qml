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
  property string selectedGpuKey: ""
  property bool summaryExpanded: false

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
    if (active === 0 && paused === 0 && root.engineSummaryText === "") return ""
    var parts = []
    if (active > 0 || paused > 0) {
      parts.push(active + " active")
      if (paused > 0) parts.push(paused + " paused")
    }
    var slots = Number(root.fleet.inferenceSlots || 0) + Number(root.fleet.inferenceQueueRunning || 0)
    if (slots > 0) parts.push(slots + " busy")
    if (root.engineSummaryText !== "") parts.push(root.engineSummaryText)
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
  readonly property bool gatewayVisible: root.aiFleetText !== ""
    || root.aiInferenceVisible || root.aiVmVisible || root.engineRows.length > 0
  readonly property bool gatewayAlarm: {
    var r = root.fleet ? root.fleet.aiRouter : null
    return !!r && (r.ok !== true || (r.gateway && r.gateway.ready === false))
  }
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
  function aiInferenceActive(data) {
    return data && data.active ? data.active : ({})
  }

  readonly property bool revenueReady: !!root.fleet && root.fleet.revenueReady
    && root.fleet.anyOnline && root.fleet.revenueError === ""
  readonly property string earningsText: root.revenueReady
    ? Format.formatFiat(root.fleet.totalDayFiat, root.fleet.revenueCurrency) + "/day" : ""

  // Gateway summary helpers: prefer VM 5m values when VictoriaMetrics
  // answered, otherwise fall back to the local rolling snapshot. The overview
  // card shows one short line; the panel keeps the HUD cells, sessions, lanes
  // and engine cards for the deeper view.
  function aiGatewayDecodeText() {
    if (root.aiVmVisible && root.aiVm.decodeTokS !== null && root.aiVm.decodeTokS !== undefined)
      return Format.formatRate(Number(root.aiVm.decodeTokS))
    return root.aiInferenceRateText(root.aiInference)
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
  readonly property string gatewaySummaryShort: {
    var f = root.fleet ? root.fleet.aiFleet : null
    var r = root.fleet && root.fleet.aiRouter ? root.fleet.aiRouter : (f ? f.router : null)
    if (!r) {
      var fallback = []
      if (root.aiVmVisible || root.aiInferenceVisible) {
        fallback.push(root.aiGatewayDecodeText() + " tok/s")
        fallback.push(String(root.aiGatewayActiveRequests()) + " in flight")
      }
      return fallback.join("  ·  ")
    }
    if (r.ok !== true) return "down"
    var gateway = r.gateway || ({})
    var status = "ok"
    if (gateway.ready === false) status = "not ready"
    else if (gateway.warmed === false) status = "warming"
    var parts = [status]
    var lanes = f && f.lanes ? f.lanes : []
    var healthy = 0
    for (var i = 0; i < lanes.length; i++) {
      if (lanes[i].available === true
          || (lanes[i].available === undefined && lanes[i].healthy === true)) healthy++
    }
    if (lanes.length > 0) parts.push(healthy + "/" + lanes.length + " lanes")
    if (root.aiVmVisible || root.aiInferenceVisible) {
      parts.push(root.aiGatewayDecodeText() + " tok/s")
      var inFlight = String(root.aiGatewayActiveRequests()) + " in flight"
      var waiting = root.aiGatewayWaiting()
      if (waiting > 0) inFlight += " · " + waiting + " wait"
      parts.push(inFlight)
    }
    return parts.join("  ·  ")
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

  function gpuRowKey(miner) {
    if (!miner) return ""
    return String(miner.host || "") + "|" + String(miner.unit || miner.label || "")
  }

  function toggleGpuDetail(key) {
    if (key === "") return
    root.selectedGpuKey = root.selectedGpuKey === key ? "" : key
  }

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
      if (name.indexOf(host) >= 0 || lane.indexOf(host) >= 0) return c
    }
    return null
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
              visible: false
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

        // ---- Gateway and AI summary: one quiet line each, click for depth ---
        BorderSurface {
          id: summaryTile
          visible: root.aiSummaryText !== "" || root.gatewayVisible
          width: parent.width
          implicitHeight: (root.summaryExpanded
            ? summaryColumn.implicitHeight + summaryShelf.implicitHeight + Style.space(22)
            : summaryColumn.implicitHeight + Style.space(16))
          radius: Style.cornerRadius + Style.space(4)
          color: root.alpha(root.foreground, summaryHover.containsMouse ? 0.055 : 0.032)
          borderSpec: Border.none()

          Behavior on color { ColorAnimation { duration: Style.duration(120) } }

          MouseArea {
            id: summaryHover
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton
            cursorShape: Qt.PointingHandCursor
            onClicked: root.summaryExpanded = !root.summaryExpanded

            PanelToolTip {
              visible: summaryHover.containsMouse
              fontFamily: root.fontFamily
              text: (root.aiFleetText !== "" ? root.aiFleetText + "\n" : "")
                + "Click to expand gateway and AI detail"
            }
          }

          Column {
            id: summaryColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.topMargin: Style.space(10)
            anchors.leftMargin: Style.space(10)
            anchors.rightMargin: Style.space(24)
            spacing: Style.space(5)

            Item {
              visible: root.aiSummaryText !== ""
              width: parent.width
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

            Item {
              visible: root.gatewayVisible && root.gatewaySummaryShort !== ""
              width: parent.width
              implicitHeight: Math.max(gatewayTag.implicitHeight, gatewayText.implicitHeight)

              BorderSurface {
                id: gatewayTag
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: gatewayTagLabel.implicitWidth + Style.space(10)
                height: gatewayTagLabel.implicitHeight + Style.space(4)
                radius: Style.cornerRadius
                color: root.alpha(root.gatewayAlarm ? root.urgent : root.accent, 0.16)
                borderSpec: Border.none()

                Text {
                  id: gatewayTagLabel
                  anchors.centerIn: parent
                  text: "GATEWAY"
                  color: root.gatewayAlarm ? root.urgent : root.accent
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
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: root.gatewaySummaryShort
                color: root.gatewayAlarm ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }
            }
          }

          Column {
            id: summaryShelf
            visible: root.summaryExpanded
            anchors.top: summaryColumn.bottom
            anchors.topMargin: Style.space(6)
            anchors.left: parent.left
            anchors.right: parent.right
            spacing: Style.space(6)

            Text {
              visible: root.aiFleetText !== ""
              width: parent.width
              text: root.aiFleetText
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              textFormat: Text.PlainText
            }

            Text {
              visible: root.engineSummaryText !== ""
              width: parent.width
              text: "Engines: " + root.engineSummaryText
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              textFormat: Text.PlainText
            }

            Button {
              text: "Open full panel"
              visible: false
              bordered: false
              foreground: root.foreground
              accent: root.accent
              background: root.alpha(root.foreground, 0.055)
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(3)
              onClicked: if (root.hostWidget) root.hostWidget.open()
            }
          }

          Text {
            anchors.right: parent.right
            anchors.rightMargin: Style.space(9)
            anchors.top: parent.top
            anchors.topMargin: Style.space(10)
            text: "\u{F0142}"
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            textFormat: Text.PlainText
          }

        }

        // ---- Machines: one calm row per GPU, click a row for the focused detail ---
        SectionLabel {
          visible: root.rows.length > 0
          width: parent.width
          text: "Machines"
          rightText: root.rows.length + (root.rows.length === 1 ? " GPU" : " GPUs")
          foreground: root.foreground
          fontFamily: root.fontFamily
        }

        // ---- Rows ---------------------------------------------------------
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

            Column {
              id: rowItem
              required property var modelData
              readonly property string rowKey: root.gpuRowKey(modelData.miner)

              width: rowsColumn.width
              spacing: Style.space(6)

              Item {
                width: parent.width
                implicitHeight: desktopRow.implicitHeight

                // Click the row background to slide open this machine's detail
                // drawer in place. The row controls consume their own clicks first.
                MouseArea {
                  anchors.fill: parent
                  acceptedButtons: Qt.LeftButton
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.toggleGpuDetail(rowItem.rowKey)
                }

                DesktopRow {
                  id: desktopRow
                      width: parent.width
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

              GpuDetail {
                visible: rowItem.rowKey !== "" && root.selectedGpuKey === rowItem.rowKey
                width: parent.width
                miner: rowItem.modelData.miner
                gpu: rowItem.modelData.gpu
                engine: root.engineForMiner(rowItem.modelData.miner)
                companion: root.residentForMiner(rowItem.modelData.miner)
                foreground: root.foreground
                urgent: root.urgent
                fontFamily: root.fontFamily
                tempWarnC: root.tempWarnC
                tempAlarmC: root.tempAlarmC
                onCloseRequested: root.toggleGpuDetail(rowItem.rowKey)
              }
            }
          }
        }
      }
    }
  }
}
