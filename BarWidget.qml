pragma ComponentBehavior: Bound

import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "util/format.js" as Format

// Bar widget for the mining fleet — entry point and data owner.
//
// The Main instance lives HERE, not in the panel: the bar widget is mounted
// for the whole session while the panel is created and destroyed. Polling has
// to outlive the panel, and the bar text needs data before the panel ever
// opens. Panel.qml reads it back through `hostWidget.fleet`.
//
// `data` is NOT usable as a property name — every QML Item already has a
// read-only `data` (its default children list), and assigning it silently
// fails, leaving every binding undefined.
BarWidget {
  id: root

  // One-shot GPU focus target passed from the card to the panel.
  property string panelFocusMiner: ""
  moduleName: "io.github.reverb256.miners"

  readonly property string pluginId: "io.github.reverb256.miners"

  // The single source of fleet data, owned by the bar widget.
  readonly property alias fleet: fleetData
  property string actionError: ""

  Main {
    id: fleetData
    settings: root.settings
    onActionFailed: function(message) {
      root.reportActionError(message)
    }
  }

  Timer {
    id: actionErrorTimer
    interval: 12000
    repeat: false
    onTriggered: root.actionError = ""
  }

  function reportActionError(message) {
    root.actionError = String(message || "")
    if (root.actionError !== "") actionErrorTimer.restart()
    if (panelLoader.item && panelLoader.item.reportActionError)
      panelLoader.item.reportActionError(message)
  }

  function injectPanel() {
    var target = panelLoader.item
    if (!target) return
    if ("bar" in target) target.bar = root.bar
    if ("settings" in target) target.settings = root.settings
    if ("anchorItem" in target) target.anchorItem = button
    if ("hostWidget" in target) target.hostWidget = root
  }

  function refresh() { fleetData.refresh() }

  function togglePanel() {
    if (panelLoader.item && panelLoader.item.toggle) panelLoader.item.toggle()
  }

  // Shape contract for shell.summon/hide/toggle routing: Bar.findPanelWidget
  // requires open/close/opened on the bar-widget root.
  readonly property bool opened: panelLoader.item ? panelLoader.item.opened === true : false

  function open() {
    if (panelLoader.item && panelLoader.item.open) panelLoader.item.open()
  }

  function close() {
    if (panelLoader.item && panelLoader.item.close) panelLoader.item.close()
  }

  // Forwarded so this widget can stand in for the panel as the bar's popout
  // identity: Bar.requestPopout prefers closeForPopoutSwitch over close, and
  // KeyboardPanel reads popoutSwitchClosing back off its owner.
  readonly property bool popoutSwitchClosing: panelLoader.item ? panelLoader.item.popoutSwitchClosing === true : false

  function closeForPopoutSwitch() {
    if (panelLoader.item && panelLoader.item.closeForPopoutSwitch)
      panelLoader.item.closeForPopoutSwitch()
  }

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property string barDisplay: String(setting("barDisplay", "Hashrate"))
  readonly property bool iconOnly: barDisplay === "Icon only"
  readonly property bool showPower: barDisplay === "Hashrate and power"
  readonly property bool showEarnings: barDisplay === "Earnings ($/day)"
  readonly property int tempAlarmC: Number(setting("tempAlarmC", 80))

  // nf-md-pickaxe. JetBrainsMono Nerd Font has no U+26CF, so the Unicode
  // pickaxe fell through to a fallback font and sat off-baseline.
  readonly property string minerGlyph: "\u{F08B7}"

  // The loaded-model count rides next to the hashrate and the GPU alert list
  // (heat + VRAM pressure; unreliable sensors excluded in Model.js) turns
  // the widget urgent — the whole fleet answer at a glance.
  readonly property string modelsGlyph: "\u{F2DB}"   // nf-fa-microchip
  readonly property string modelsText: fleetData.modelsLoaded > 0
    ? root.modelsGlyph + " " + fleetData.modelsLoaded
    : ""
  // Loaded is not working: an idle llama server still holds its model. The
  // bolt appears only while a slot is processing or a ComfyUI job is running,
  // and counts those runs rather than deployments or loaded models.
  readonly property string inferenceGlyph: "\u{F0E7}"   // nf-fa-bolt
  readonly property int inferenceRuns: fleetData.inferenceSlots + fleetData.inferenceQueueRunning
  readonly property var aiInference: fleetData.aiInference
  readonly property bool aiInferenceOk: !!root.aiInference && root.aiInference.ok === true
  function aiInferenceRate(data) {
    if (!data) return null
    if (data.tokS !== null && data.tokS !== undefined) return Number(data.tokS)
    if (data.tokS5m !== null && data.tokS5m !== undefined) return Number(data.tokS5m)
    if (data.tokSAvg !== null && data.tokSAvg !== undefined) return Number(data.tokSAvg)
    return null
  }
  readonly property string inferenceText: {
    if (!fleetData.inferenceBusy) return ""
    var text = root.inferenceGlyph + " " + root.inferenceRuns
    if (root.aiInferenceOk) {
      var rate = root.aiInferenceRate(root.aiInference)
      if (rate !== null && isFinite(rate))
        text += " · " + Format.formatRate(rate) + " tok/s"
    }
    return text
  }
  readonly property bool gpuAlarming: fleetData.gpuAlertList.length > 0

  // Heat is the one thing worth pulling the eye to the bar for — plus the
  // GPU alerts (which already skip unreliable sensors).
  readonly property bool alarming: {
    if (root.gpuAlarming) return true
    var miners = fleetData.miners
    for (var i = 0; i < miners.length; i++) {
      if (miners[i].online && Number(miners[i].temp || 0) >= root.tempAlarmC) return true
    }
    return false
  }

  readonly property string barText: {
    if (iconOnly) return ""
    if (!fleetData.initialized) return ""
    if (!fleetData.anyOnline) return ""
    if (showEarnings) {
      // No rate yet -> fall back to a bare icon rather than a fake "$0.00".
      if (!fleetData.revenueReady) return ""
      // All-in: PRL fleet + the win-b XMR CPU miner (folded same as the panel).
      return Format.formatFiat(fleetData.totalDayFiat, fleetData.revenueCurrency) + "/day"
    }
    var text = Format.formatHashrate(fleetData.totalHashrate)
    if (showPower) text += "  " + Format.formatPower(fleetData.totalPower)
    if (root.modelsText !== "") text += "  " + root.modelsText
    if (root.inferenceText !== "") text += "  " + root.inferenceText
    return text
  }

  readonly property string tooltipSummary: {
    if (fleetData.lastError !== "") return "GPU Fleet: " + fleetData.lastError
    if (!fleetData.initialized) return "GPU Fleet: loading…"
    if (!fleetData.anyOnline) return "GPU Fleet: nothing running (" + fleetData.configuredCount + " configured)"
    var lines = ["Fleet  " + Format.formatHashrate(fleetData.totalHashrate)
      + "  ·  " + Format.formatPower(fleetData.totalPower)
      + "  ·  " + fleetData.gpuCount + " GPU" + (fleetData.gpuCount === 1 ? "" : "s")]
    if (fleetData.gpuTotal > 0)
      lines.push("GPUs  " + fleetData.gpuTotal
        + "  ·  VRAM " + Format.formatMiB(fleetData.vramUsed) + " / " + Format.formatMiB(fleetData.vramTotal)
        + "  ·  " + fleetData.modelsLoaded + " model" + (fleetData.modelsLoaded === 1 ? "" : "s") + " loaded"
        + (fleetData.inferenceBusy ? "  ·  " + fleetData.inferenceRuns + " running" : ""))
    if (fleetData.inferenceBusy) {
      var run = fleetData.inferenceSlots + " slot" + (fleetData.inferenceSlots === 1 ? "" : "s") + " busy"
      if (fleetData.inferenceQueueRunning > 0)
        run += "  ·  queue " + fleetData.inferenceQueueRunning
          + (fleetData.inferenceQueuePending > 0 ? " (+" + fleetData.inferenceQueuePending + ")" : "")
      if (fleetData.inferenceTokensIn > 0 || fleetData.inferenceTokensOut > 0)
        run += "  ·  " + fleetData.inferenceTokensIn + " tok in / " + fleetData.inferenceTokensOut + " out"
      lines.push("Inference  " + run)
    }
    if (root.aiInferenceOk) {
      var inf = root.aiInference
      var rate = root.aiInferenceRate(inf)
      var loadBits = []
      if (rate !== null && isFinite(rate)) {
        var rateBit = "decode " + Format.formatRate(rate) + " tok/s"
        if (inf.tokS === null || inf.tokS === undefined) rateBit += " avg"
        loadBits.push(rateBit)
      }
      if (inf.tokS5m !== null && inf.tokS5m !== undefined)
        loadBits.push("5m " + Format.formatRate(Number(inf.tokS5m)))
      if (inf.prefillTokS !== null && inf.prefillTokS !== undefined)
        loadBits.push("prefill " + Format.formatRate(Number(inf.prefillTokS)) + " tok/s")
      var ttft = inf.ttft || ({})
      if (Number(ttft.count || 0) > 0
          && ttft.p50Seconds !== null && ttft.p50Seconds !== undefined)
        loadBits.push("TTFT p50 " + Format.formatSeconds(Number(ttft.p50Seconds))
          + " · p95 " + Format.formatSeconds(Number(ttft.p95Seconds)))
      var active = inf.active || ({})
      loadBits.push(Number(active.requests || 0) + " active")
      if (Number(active.waiting || 0) > 0) loadBits.push(Number(active.waiting) + " waiting")
      lines.push("Inference load  " + loadBits.join("  ·  "))
      var sessionList = Array.isArray(inf.sessions) ? inf.sessions : []
      for (var sl = 0; sl < sessionList.length && sl < 3; sl++) {
        var session = sessionList[sl] || ({})
        var sessionRate = root.aiInferenceRate(session)
        var sessionBits = [sessionRate !== null && isFinite(sessionRate)
          ? Format.formatRate(sessionRate) + " tok/s" : "—"]
        if (Number(session.ttftCount || 0) > 0
            && session.ttftP50Seconds !== null && session.ttftP50Seconds !== undefined)
          sessionBits.push("TTFT " + Format.formatSeconds(Number(session.ttftP50Seconds))
            + " / " + Format.formatSeconds(Number(session.ttftP95Seconds)))
        sessionBits.push(Format.formatTokens(Number(session.tokensOut || 0)) + " out")
        lines.push("  " + String(session.client || "unknown") + "  " + sessionBits.join("  ·  "))
      }
      if (sessionList.length > 3) lines.push("  +" + (sessionList.length - 3) + " more")
    }
    if (fleetData.aiVmOk) {
      var vm = fleetData.aiVm
      var vmBits = []
      if (vm.decodeTokS !== null && vm.decodeTokS !== undefined)
        vmBits.push("decode " + Format.formatRate(Number(vm.decodeTokS)) + " tok/s")
      if (vm.prefillTokS !== null && vm.prefillTokS !== undefined)
        vmBits.push("prefill " + Format.formatRate(Number(vm.prefillTokS)) + " tok/s")
      if (vm.ttftP50Seconds !== null && vm.ttftP50Seconds !== undefined
          && vm.ttftP95Seconds !== null && vm.ttftP95Seconds !== undefined)
        vmBits.push("TTFT p50 " + Format.formatSeconds(Number(vm.ttftP50Seconds))
          + " · p95 " + Format.formatSeconds(Number(vm.ttftP95Seconds)))
      if (vm.activeRequests !== null && vm.activeRequests !== undefined) {
        var activeBit = Number(vm.activeRequests) + " active"
        if (Number(vm.waiting || 0) > 0) activeBit += " · " + Number(vm.waiting) + " waiting"
        vmBits.push(activeBit)
      }
      lines.push("VM " + String(vm.windowLabel || "5m") + "  " + vmBits.join("  ·  ")
        + (vm.stale === true ? "  ·  stale" : ""))
    }
    var gatewayRouter = fleetData.aiRouter || ({})
    var gatewayHealth = gatewayRouter.gateway || ({})
    if (gatewayRouter.ok === true) {
      var gatewayBits = [
        "ready " + (gatewayHealth.ready === true ? "yes" : (gatewayHealth.ready === false ? "no" : "?")),
        "warmed " + (gatewayHealth.warmed === true ? "yes" : (gatewayHealth.warmed === false ? "no" : "?")),
      ]
      var gatewayMetrics = gatewayRouter.metrics || ({})
      var safeguards = gatewayMetrics.safeguards || ({})
      if (Number(safeguards.total || 0) > 0)
        gatewayBits.push("safeguards " + Number(safeguards.flagged || 0) + " flagged / " + Number(safeguards.total))
      var moderation = gatewayMetrics.moderation || ({})
      if (Number(moderation.flagged || 0) > 0)
        gatewayBits.push("moderation " + Number(moderation.flagged) + " flagged")
      var grants = Number(gatewayMetrics.admissionGrants || 0)
      if (grants > 0) gatewayBits.push(grants + " admission grants")
      lines.push("Gateway  " + gatewayBits.join("  ·  "))
    }
    if (fleetData.laneRows && fleetData.laneRows.length > 0) {
      lines.push("Lanes  " + String(fleetData.laneSummaryText || ""))
      var laneList = fleetData.laneRows
      for (var li = 0; li < laneList.length && li < 8; li++) {
        var lane = laneList[li] || ({})
        lines.push("  " + String(lane.kindLabel || "LANE") + " " + String(lane.name || "")
          + "  " + String(lane.stateLabel || lane.state || "unknown")
          + (String(lane.detailText || "") !== "" ? "  ·  " + String(lane.detailText) : ""))
      }
      if (laneList.length > 8) lines.push("  +" + (laneList.length - 8) + " more")
    }
    if (fleetData.aiActiveOrigins && fleetData.aiActiveOrigins.length > 0) {
      var activeBits = []
      var activeList = fleetData.aiActiveOrigins
      for (var ai = 0; ai < activeList.length && ai < 3; ai++) {
        var active = activeList[ai] || ({})
        var activeBit = String(active.label || active.clientIp || "")
        var phase = String(active.phase || "")
        if (phase !== "") activeBit += " " + phase
        var elapsed = active.elapsedMs
        if (elapsed !== null && elapsed !== undefined)
          activeBit += " " + (Number(elapsed) / 1000).toFixed(1) + "s"
        activeBits.push(activeBit)
      }
      if (activeList.length > 3) activeBits.push("+" + (activeList.length - 3))
      lines.push("In flight  " + activeBits.join("  ·  "))
    }
    if (fleetData.aiOrigins && fleetData.aiOrigins.length > 0) {
      var sourceBits = []
      var sourceList = fleetData.aiOrigins
      for (var si = 0; si < sourceList.length && si < 3; si++) {
        var source = sourceList[si] || ({})
        sourceBits.push(String(source.label || source.clientIp || "")
          + " (" + Number(source.requests || 0) + ")")
      }
      if (sourceList.length > 3) sourceBits.push("+" + (sourceList.length - 3))
      lines.push("Inference sources  " + sourceBits.join("  ·  "))
    }
    for (var hp = 0; hp < fleetData.hostPowers.length; hp++) {
      var hostPower = fleetData.hostPowers[hp]
      var powerParts = []
      for (var pe = 0; pe < hostPower.entries.length; pe++)
        powerParts.push(hostPower.entries[pe].label + " " + hostPower.entries[pe].value)
      lines.push(hostPower.title + "  " + powerParts.join("  ·  "))
    }
    for (var a = 0; a < fleetData.gpuAlertList.length && a < 3; a++)
      lines.push("! " + fleetData.gpuAlertList[a])
    for (var i = 0; i < fleetData.miners.length; i++) {
      var miner = fleetData.miners[i]
      if (!miner.online) continue
      lines.push(miner.host + " " + miner.label + "   " + miner.hashrateText
        + "  " + miner.powerText + "  " + Number(miner.temp || 0).toFixed(0) + "°C")
    }
    if (fleetData.revenueReady) {
      var day = fleetData.totalDayFiat
      var line = "≈ " + Format.formatFiat(day, fleetData.revenueCurrency) + "/day"
        + "  ·  " + Format.formatFiat(day * 30, fleetData.revenueCurrency) + "/mo"
      if (fleetData.xmrRevenueReady && fleetData.xmrDayFiat > 0)
        line += "  (incl. XMR " + Format.formatFiat(fleetData.xmrDayFiat, fleetData.revenueCurrency) + "/day)"
      lines.push(line)
    }
    return lines.join("\n")
  }

  implicitWidth: iconButton.visible ? iconButton.implicitWidth : textButton.implicitWidth
  implicitHeight: iconButton.visible ? iconButton.implicitHeight : textButton.implicitHeight

  onBarChanged: injectPanel()
  onSettingsChanged: injectPanel()

  // Panel content, loaded from source (not sourceComponent) so the loader
  // resolves it the same way the first-party widgets do.
  Loader {
    id: panelLoader
    active: true
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
    }
  }

  // One persistent desktop card per bar screen (bottom-right, behind normal
  // windows). The bar widget already owns the fleet poll for its monitor, so
  // the card adds no extra poller. Disable with the desktopCard setting.
  DesktopCard {
    id: desktopCard
    fleet: root.fleet
    targetScreen: root.QsWindow.window ? root.QsWindow.window.screen : null
    hostWidget: root
    cardEnabled: root.setting("desktopCard", true) !== false
    actionError: root.actionError
    foreground: root.foreground
    urgent: root.urgent
    fontFamily: root.fontFamily
    tempWarnC: Number(root.setting("tempWarnC", 70))
    tempAlarmC: root.tempAlarmC
  }

  // One button that switches presentation: the icon-only form uses
  // BarIconButton's square slot, the labelled form uses WidgetButton.
  Item {
    id: button
    anchors.fill: parent

    BarIconButton {
      id: iconButton
      anchors.fill: parent
      visible: root.iconOnly || root.barText === ""
      bar: root.bar
      text: root.minerGlyph
      active: root.alarming || fleetData.lastError !== ""
      activeColor: root.urgent
      // Nothing running is worth saying quietly rather than loudly.
      dimmed: fleetData.initialized && !fleetData.anyOnline && fleetData.lastError === ""
      tooltipText: root.tooltipSummary
      slotSize: Style.bar.statusSlot

      onPressed: function(buttonCode) {
        if (buttonCode === Qt.MiddleButton) root.refresh()
        else root.togglePanel()
      }
    }

    WidgetButton {
      id: textButton
      anchors.fill: parent
      visible: !iconButton.visible
      bar: root.bar
      text: root.minerGlyph + "  " + root.barText
      active: root.alarming
      activeColor: root.urgent
      tooltipText: root.tooltipSummary

      onPressed: function(buttonCode) {
        if (buttonCode === Qt.MiddleButton) root.refresh()
        else root.togglePanel()
      }
    }
  }

  readonly property real iconWidth: iconButton.implicitWidth
  readonly property real textWidth: textButton.implicitWidth
}