pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../util/format.js" as Format

// Desktop-card row: the same data and controls as MinerRow, laid out for a
// compact widget instead of the full panel list.
//
// Apple-ish clarity on the Omarchy token system:
//   - the GPU model is the primary label, the host is a quiet caption after it
//   - one small status dot + one state word carry the state; colour is never
//     the only cue
//   - readings sit under the name; the hashrate and its baseline bar anchor
//     to the right of the text column so every number lines up
//   - the two-slot control rail stays fixed width, so a hold clearing never
//     moves a number sideways
//   - a resident AI workload gets its own quiet third line instead of
//     squeezing the readings line
Item {
  id: root

  required property var miner
  property var gpu: null
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  property int tempWarnC: 70
  property int tempAlarmC: 80
  property bool busy: false
  property string earningsText: ""
  property string pausedBy: ""
  property string pausedReason: ""
  property string pausedSince: ""
  property var fleet: null
  property var companion: null

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property bool online: !!miner && miner.online === true
  readonly property bool paused: !!miner && miner.paused === true
  readonly property bool unknown: !!miner && miner.hostReachable === false && !online && !paused
  readonly property bool controllable: !root.miner || root.miner.controllable !== false
  readonly property bool switchable: !!root.miner && !root.unknown
    && !!root.miner.softwareOptions && root.miner.softwareOptions.length > 1

  readonly property bool evictHeld: !!root.miner && root.paused
    && root.miner.brokerHeld === true
    && (String(root.miner.brokerHoldMode || "") === "evict"
        || root.miner.brokerResidentEvicted === true)
  // Independent LLM load/unload control: shown only on a card whose broker
  // entry advertises a resident model lane. Loaded means the resident is not
  // evicted and its companion workload (when known) is not paused.
  readonly property bool hasLlm: !!root.miner
    && String(root.miner.brokerResident || "") !== ""
  readonly property bool llmLoaded: root.hasLlm
    && root.miner.brokerResidentEvicted !== true
    && !(root.companion && root.companion.managed === true
         && root.companion.state === "paused")
  readonly property bool canToggleLlm: !root.unknown && root.controllable
    && root.hasLlm && root.pausedBy === ""
  readonly property string llmName: root.miner
    ? String(root.miner.brokerResident || "resident") : "resident"
  // One of the three broker-backed modes for a card with a resident LLM lane.
  readonly property string llmMode: root.hasLlm
    ? String(root.miner.llmMode || "") : ""
  readonly property bool modeSelectable: root.hasLlm && !root.unknown
    && root.controllable && root.pausedBy === ""

  readonly property int controlBoxSize: Math.max(24, Math.round(Style.space(26)))
  // Three reserved slots for every row: the 3-mode selector on an LLM card,
  // or the existing two controls on a miner-only card. A fixed width keeps
  // the meter column aligned across rows.
  readonly property int modeSegmentWidth: Style.space(36)
  readonly property int controlLaneWidth: modeSegmentWidth * 3 + Style.space(4) * 2
  readonly property int rateWidth: Style.space(88)

  readonly property var facts: Model.rowFacts(root.miner, root.gpu, root.tempAlarmC)
  readonly property string shortName: facts.shortName
  readonly property real temp: facts.temp
  readonly property real power: facts.power
  readonly property bool tempAlarming: facts.hot
  readonly property bool lowHashrate: facts.low

  // True work state: an online miner with zero hashrate is idle, or "AI using
  // GPU" while the broker reports its activity paused / the resident AI
  // workload is active. "active" now means hashing, not merely running.
  readonly property bool aiBusy: root.online && root.facts.hashrate <= 0
    && (!!(root.miner && root.miner.brokerActivityPaused === true)
        || (!!root.companion && String(root.companion.state || "") === "active"))
  readonly property bool mining: root.online && root.facts.hashrate > 0
  readonly property string stateLabel: root.paused
    ? "paused"
    : (root.online
        ? (root.aiBusy ? "AI using GPU" : (root.mining ? "active" : "idle"))
        : (root.unknown ? "unknown" : "inactive"))
  readonly property color stateColor: root.online
    ? (root.aiBusy ? root.accent : (root.mining ? root.accent : root.dim))
    : (root.paused ? (root.pausedBy !== "" ? root.urgent : root.dim) : root.urgent)
  readonly property color stateDotColor: root.online
    ? (root.aiBusy ? root.accent : (root.mining ? root.accent : root.dim))
    : (root.pausedBy !== "" ? root.urgent : (root.paused ? root.dim : root.urgent))

  readonly property string rateText: root.online
    ? Format.formatHashrate(facts.hashrate)
    : ""

  readonly property string shareText: {
    if (!root.online || !root.miner) return ""
    var rate = Number(root.miner.shareRatePerHour || 0)
    if (rate > 0) return Math.round(rate) + " sh/h"
    var age = Number(root.miner.lastShareAgeSec || 0)
    if (age > 0) return "last share " + root.ageText(age)
    return ""
  }

  function ageText(seconds) {
    var value = Math.max(0, Number(seconds || 0))
    if (value < 90) return Math.round(value) + "s ago"
    if (value < 5400) return Math.round(value / 60) + "m ago"
    return Math.round(value / 3600) + "h ago"
  }

  readonly property string holdAgeText: {
    if (!root.pausedBy || !root.pausedSince) return ""
    var ts = Number(root.pausedSince)
    if (!ts || ts <= 0) return ""
    var ageSec = (Date.now() - ts) / 1000
    return "held " + root.ageText(ageSec)
  }

  readonly property string holdDetailText: {
    if (!root.pausedBy) return ""
    var parts = []
    if (root.pausedReason !== "") parts.push(root.pausedReason)
    if (root.holdAgeText !== "") parts.push(root.holdAgeText)
    return parts.join(" · ")
  }

  readonly property string modeDetailText: {
    if (!root.miner) return ""
    if (root.hasLlm && root.llmMode !== "" && !root.paused)
      return root.llmMode === "co-mining"
        ? "co-mining" + (root.miner.brokerActivityPaused === true ? " · miner paused for request" : "")
        : root.modeName(root.llmMode)
    if (!root.paused) return ""
    if (root.evictHeld) return "resident evicted"
    if (root.miner.brokerHeld === true && String(root.miner.brokerResident || "") !== "")
      return "hold · resident kept"
    return ""
  }

  // Online rows: power and share throughput. The temperature is a separate
  // text so it can take the urgent colour alone; a low baseline shows in the
  // urgent rate and meter instead of an ellipsized sentence here.
  readonly property string activeDetailText: {
    if (!root.online) return ""
    var parts = []
    if (root.power > 0) parts.push(Format.formatPower(root.power))
    if (root.shareText !== "") parts.push(root.shareText)
    if (root.miner && root.miner.throttled === true) parts.push("throttled")
    return parts.join(" · ")
  }

  // Offline rows: who holds the pause, why, and the hold mode. Companion
  // detail lives on its own line below.
  readonly property string offlineDetailText: {
    if (root.online) return ""
    var parts = []
    if (root.holdDetailText !== "") parts.push(root.holdDetailText)
    if (root.modeDetailText !== "") parts.push(root.modeDetailText)
    return parts.join(" · ")
  }

  readonly property string companionText: {
    if (!root.companion) return ""
    var c = root.companion
    var p = c.probe || ({})
    var name = String(c.label || c.id || "")
    var cut = name.indexOf(" · ")
    if (cut > 0) name = name.slice(0, cut)
    var prof = String(c.profile || "")
    var head = name + (prof !== "" ? " " + prof : "")
    var activity = ""
    if (String(c.state || "") === "paused") activity = "paused"
    else if (p.health === true) {
      var run = Number(p.requestsRunning || 0)
      var wait = Number(p.requestsWaiting || 0)
      activity = run > 0 ? run + " req" : "idle"
      if (wait > 0) activity += " · " + wait + " queued"
    } else if (p.health === false) {
      activity = "probe down"
    }
    return activity !== "" ? head + " · " + activity : head
  }

  function compactCount(value) {
    var n = Number(value || 0)
    if (n >= 1e9) return (n / 1e9).toFixed(1).replace(/\.0$/, "") + "B"
    if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M"
    if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k"
    return String(Math.round(n))
  }

  readonly property string companionTooltip: {
    if (!root.companion) return ""
    var c = root.companion
    var p = c.probe || ({})
    var bits = []
    if (String(c.profile || "") !== "")
      bits.push("profile " + c.profile
        + (String(c.servingMode || "") !== "" ? " (" + c.servingMode + ")" : ""))
    if (String(c.state || "") === "paused") bits.push("paused")
    else if (p.health === false) bits.push("probe down")
    var modelId = String(c.model || p.model || "")
    if (modelId === "" && p.models && p.models.length > 0)
      modelId = String(p.models[0].id || "")
    if (modelId !== "") bits.push("model " + modelId)
    if (p.health === true) {
      bits.push(Number(p.requestsRunning || 0) + " running")
      if (Number(p.requestsWaiting || 0) > 0) bits.push(Number(p.requestsWaiting) + " waiting")
      if (Number(p.kvCacheUsage || 0) > 0) bits.push("KV " + Math.round(Number(p.kvCacheUsage) * 100) + "%")
      if (Number(p.prefixCacheHitRate || 0) > 0)
        bits.push("cache " + Math.round(Number(p.prefixCacheHitRate) * 100) + "%")
      if (Number(p.tokensInTotal || 0) > 0 || Number(p.tokensOutTotal || 0) > 0)
        bits.push("tok " + root.compactCount(p.tokensInTotal) + " in / "
          + root.compactCount(p.tokensOutTotal) + " out")
    }
    var line = "resident " + String(c.label || c.id || "")
    if (bits.length > 0) line += "  ·  " + bits.join("  ·  ")
    return line
  }

  signal toggleRequested()
  signal llmLoadRequested()
  signal llmUnloadRequested()
  signal modeRequested(string target)

  property bool stopConfirm: false
  property bool llmConfirm: false
  property string pendingMode: ""

  function modeName(mode) {
    if (mode === "mining") return "mining only"
    if (mode === "model") return "model only"
    if (mode === "co-mining") return "co-mining"
    return "no mode"
  }

  function requestMode(mode) {
    if (root.busy || !root.modeSelectable) return
    if (mode === root.llmMode) return
    if (root.pendingMode === mode) {
      root.pendingMode = ""
      root.modeRequested(mode)
      return
    }
    root.pendingMode = mode
    modeConfirmTimer.restart()
  }

  function wouldStop() {
    if (!root.miner) return false
    return root.miner.managed ? !root.miner.paused : root.online
  }

  function requestToggle() {
    if (root.busy) return
    if (root.wouldStop() && !root.stopConfirm) {
      root.stopConfirm = true
      stopConfirmTimer.restart()
      return
    }
    root.stopConfirm = false
    root.toggleRequested()
  }

  function requestLlmToggle() {
    if (root.busy || !root.canToggleLlm) return
    if (root.llmLoaded && !root.llmConfirm) {
      root.llmConfirm = true
      llmConfirmTimer.restart()
      return
    }
    root.llmConfirm = false
    if (root.llmLoaded) root.llmUnloadRequested()
    else root.llmLoadRequested()
  }

  Timer {
    id: stopConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.stopConfirm = false
  }

  Timer {
    id: llmConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.llmConfirm = false
  }

  Timer {
    id: modeConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.pendingMode = ""
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  readonly property int rowPadX: Style.space(12)
  readonly property int rowPadY: Style.space(8)

  implicitHeight: leftColumn.implicitHeight + rowPadY * 2

  BorderSurface {
    id: surface
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(3)
    color: root.alpha(root.foreground, root.online
      ? (hover.containsMouse ? 0.075 : 0.045)
      : (hover.containsMouse ? 0.045 : 0.022))
    borderSpec: root.tempAlarming || (root.pausedBy !== "" && !root.online)
      ? Border.flat(root.alpha(root.urgent, 0.32), 1)
      : Border.none()
    Behavior on color { ColorAnimation { duration: Style.duration(120) } }
  }

  // ---- Left column: identity, state + readings, optional AI companion ----
  Column {
    id: leftColumn
    anchors.left: parent.left
    anchors.leftMargin: root.rowPadX
    anchors.right: metric.left
    anchors.rightMargin: Style.space(10)
    anchors.top: parent.top
    anchors.topMargin: root.rowPadY
    spacing: Style.space(3)

    Item {
      width: parent.width
      implicitHeight: Math.max(statusDot.height, modelText.implicitHeight, hostText.implicitHeight)

      Rectangle {
        id: statusDot
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(6)
        height: Style.space(6)
        radius: width / 2
        color: root.stateDotColor
      }

      Text {
        id: modelText
        anchors.left: statusDot.right
        anchors.leftMargin: Style.space(7)
        anchors.verticalCenter: parent.verticalCenter
        text: root.miner ? root.shortName : ""
        color: root.online ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: hostText
        anchors.left: modelText.right
        anchors.leftMargin: Style.spacing.sm
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.miner ? String(root.miner.host || "") : ""
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Item {
      width: parent.width
      implicitHeight: Math.max(stateText.implicitHeight, tempText.implicitHeight, detailText.implicitHeight)

      Text {
        id: stateText
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: root.stateLabel
        color: root.stateColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      Text {
        id: stateSep
        visible: root.online
          ? (root.temp > 0 || root.activeDetailText !== "")
          : root.offlineDetailText !== ""
        anchors.left: stateText.right
        anchors.leftMargin: Style.space(5)
        anchors.verticalCenter: parent.verticalCenter
        text: "·"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        textFormat: Text.PlainText
      }

      Text {
        id: tempText
        visible: root.online && root.temp > 0
        anchors.left: stateSep.right
        anchors.leftMargin: Style.space(5)
        anchors.verticalCenter: parent.verticalCenter
        text: root.temp > 0 ? root.temp.toFixed(0) + "°C" : ""
        color: root.tempAlarming ? root.urgent : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: root.tempAlarming
        textFormat: Text.PlainText
      }

      Text {
        id: detailText
        anchors.left: (tempText.visible ? tempText.right : stateSep.right)
        anchors.leftMargin: Style.space(5)
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.online ? root.activeDetailText : root.offlineDetailText
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
      }

      // Middle-click the state word switches the slot's miner binary, the
      // same quiet shortcut the panel row carries.
      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.MiddleButton
        cursorShape: root.switchable ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: if (root.switchable && root.fleet) root.fleet.switchSoftware(root.miner)
      }
    }

    Item {
      visible: root.companionText !== ""
      width: parent.width
      implicitHeight: Math.max(companionTag.implicitHeight, companionValue.implicitHeight)

      BorderSurface {
        id: companionTag
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: companionLabel.implicitWidth + Style.space(10)
        height: companionLabel.implicitHeight + Style.space(4)
        radius: Style.cornerRadius
        color: root.alpha(root.accent, 0.14)
        borderSpec: Border.none()

        Text {
          id: companionLabel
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
        id: companionValue
        anchors.left: companionTag.right
        anchors.leftMargin: Style.space(6)
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.companionText
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
      }
    }
  }

  // ---- Hashrate + baseline meter, aligned under one right rail ----------
  Item {
    id: metric
    anchors.right: controlLane.left
    anchors.rightMargin: Style.space(10)
    anchors.top: parent.top
    anchors.topMargin: root.rowPadY
    width: root.rateWidth
    height: rateValue.implicitHeight + Style.space(9)

    Text {
      id: rateValue
      visible: root.online
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      horizontalAlignment: Text.AlignRight
      text: root.rateText
      color: root.lowHashrate ? root.urgent : root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Rectangle {
      id: track
      visible: root.online && root.facts.ratio >= 0
      anchors.right: parent.right
      anchors.top: rateValue.bottom
      anchors.topMargin: Style.space(5)
      width: parent.width
      height: Style.space(4)
      radius: height / 2
      color: root.alpha(root.foreground, 0.12)
    }

    Rectangle {
      id: trackFill
      visible: track.visible
      anchors.left: track.left
      anchors.top: track.top
      anchors.bottom: track.bottom
      width: track.width * Math.max(0, root.facts.ratio)
      radius: track.radius
      color: root.lowHashrate ? root.urgent : root.accent

      Behavior on width {
        NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic }
      }
    }
  }

  // ---- Fixed two-slot control rail --------------------------------------
  Item {
    id: controlLane
    anchors.right: parent.right
    anchors.rightMargin: root.rowPadX
    anchors.verticalCenter: parent.verticalCenter
    width: root.controlLaneWidth
    height: root.controlBoxSize

    // Left slot: force-release (another actor's hold) or LLM load/unload.
    Item {
      id: forceRelease
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      visible: !root.unknown && root.controllable && root.pausedBy !== ""
      width: root.controlBoxSize
      height: root.controlBoxSize

      BorderSurface {
        anchors.fill: parent
        radius: Style.cornerRadius + Style.space(2)
        color: root.alpha(root.urgent, forceMouse.containsMouse ? 0.24 : 0.14)
        borderSpec: Border.flat(root.alpha(root.urgent, 0.55), 1)
        opacity: root.busy ? 0.55 : 1

        Text {
          anchors.centerIn: parent
          text: "\u{F0E47}"
          color: root.urgent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          textFormat: Text.PlainText
        }
      }

      MouseArea {
        id: forceMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: if (root.fleet) root.fleet.forceRelease(root.miner)
        PanelToolTip {
          visible: forceMouse.containsMouse
          fontFamily: root.fontFamily
          text: "Force-release hold by " + root.pausedBy
            + (root.pausedReason !== "" ? " · " + root.pausedReason : "")
            + (root.pausedSince !== "" ? " · held " + root.ageText((Date.now() - Number(root.pausedSince || 0)) / 1000) : "")
        }
      }
    }

    // LLM load/unload: the left slot works the card's resident model on its
    // own through the broker's resident-only path. The right checkbox stays
    // the miner's pause/resume; this control appears only when the broker
    // reports a resident lane for this GPU.
    Item {
      id: llmControl
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      visible: root.canToggleLlm && !root.modeSelectable
      width: root.controlBoxSize
      height: root.controlBoxSize

      BorderSurface {
        anchors.fill: parent
        radius: Style.cornerRadius + Style.space(2)
        color: root.llmLoaded
          ? root.alpha(root.accent, llmMouse.containsMouse ? 0.28 : 0.20)
          : root.alpha(root.foreground, llmMouse.containsMouse ? 0.10 : 0.035)
        borderSpec: root.llmConfirm
          ? Border.flat(root.alpha(root.urgent, 0.75), 1)
          : root.llmLoaded
            ? Border.flat(root.alpha(root.accent, 0.62), 1)
            : Border.flat(root.alpha(root.foreground, 0.22), 1)
        opacity: root.busy ? 0.55 : 1

        Behavior on color { ColorAnimation { duration: Style.duration(120) } }

        Text {
          anchors.centerIn: parent
          text: root.busy ? "…" : (root.llmConfirm ? "!" : "LLM")
          color: root.busy ? root.dim
            : (root.llmConfirm ? root.urgent
              : (root.llmLoaded ? root.foreground : root.alpha(root.foreground, 0.62)))
          font.family: root.fontFamily
          font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.9))
          font.bold: true
          textFormat: Text.PlainText
        }
      }

      MouseArea {
        id: llmMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.requestLlmToggle()
        PanelToolTip {
          visible: llmMouse.containsMouse
          fontFamily: root.fontFamily
          text: root.llmConfirm
            ? "Click again to unload — " + root.llmName
            : (root.llmLoaded
                ? "LLM loaded — " + root.llmName + " · click to unload"
                : "LLM unloaded — click to load " + root.llmName)
        }
      }
    }

    // Right slot: pause/resume. Checked means the desired state is running;
    // stopping arms first and needs a second click within 5 s.
    Item {
      id: control
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      visible: !root.unknown && root.controllable && !root.modeSelectable
      readonly property bool checked: !!root.miner
        && (root.miner.managed ? !root.miner.paused : root.online)
      width: root.controlBoxSize
      height: root.controlBoxSize

      BorderSurface {
        id: box
        anchors.fill: parent
        radius: Style.cornerRadius + Style.space(2)
        color: control.checked
          ? root.alpha(root.accent, controlMouse.containsMouse ? 0.28 : 0.20)
          : root.alpha(root.foreground, controlMouse.containsMouse ? 0.10 : 0.035)
        borderSpec: root.stopConfirm
          ? Border.flat(root.alpha(root.urgent, 0.75), 1)
          : control.checked
            ? Border.flat(root.alpha(root.accent, 0.62), 1)
            : Border.flat(root.alpha(root.foreground, 0.22), 1)
        opacity: root.busy ? 0.55 : 1

        Behavior on color { ColorAnimation { duration: Style.duration(120) } }

        Text {
          anchors.centerIn: parent
          text: root.busy ? "…"
            : (root.stopConfirm ? "!" : (control.checked ? "\u{F012C}" : "\u{F040A}"))
          color: root.stopConfirm ? root.urgent
            : (control.checked ? root.foreground : root.alpha(root.foreground, 0.62))
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          textFormat: Text.PlainText
        }
      }

      MouseArea {
        id: controlMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.requestToggle()
        PanelToolTip {
          visible: controlMouse.containsMouse
          fontFamily: root.fontFamily
          text: root.stopConfirm
            ? "Click again to pause — stopping a miner needs confirmation"
            : (control.checked
                ? "Hold — pause miner, keep resident"
                : "Resume miner")
        }
      }
    }

    // Three-mode selector for a card whose broker entry has a resident LLM
    // lane: Mine = mining only, Both = co-mining, Model = model only. The
    // broker pauses the miner while a request runs in co-mining and resumes
    // it after. Clicking a non-active segment arms it; a second click sends
    // the mode action (changing mode can stop the miner or unload the LLM).
    Item {
      id: modeSwitch
      anchors.fill: parent
      visible: root.modeSelectable

      Row {
        anchors.fill: parent
        spacing: Style.space(4)

        Repeater {
          model: [
            { key: "mining", label: "Mine", tip: "Mining only — miner runs, model unloaded" },
            { key: "co-mining", label: "Both", tip: "Co-mining — model loaded; miner runs and pauses while requests run" },
            { key: "model", label: "Model", tip: "Model only — model loaded, miner paused" }
          ]

          Item {
            id: modeSegment
            required property var modelData
            readonly property bool active: root.llmMode === String(modelData.key)
            readonly property bool armed: root.pendingMode === String(modelData.key)
            width: root.modeSegmentWidth
            height: root.controlBoxSize

            BorderSurface {
              anchors.fill: parent
              radius: Style.cornerRadius + Style.space(2)
              color: modeSegment.active
                ? root.alpha(root.accent, modeMouse.containsMouse ? 0.28 : 0.20)
                : root.alpha(root.foreground, modeMouse.containsMouse ? 0.10 : 0.035)
              borderSpec: modeSegment.armed
                ? Border.flat(root.alpha(root.urgent, 0.75), 1)
                : modeSegment.active
                  ? Border.flat(root.alpha(root.accent, 0.62), 1)
                  : Border.flat(root.alpha(root.foreground, 0.22), 1)
              opacity: root.busy ? 0.55 : 1

              Behavior on color { ColorAnimation { duration: Style.duration(120) } }

              Text {
                anchors.centerIn: parent
                text: root.busy ? "…" : (modeSegment.armed ? "!" : String(modeSegment.modelData.label))
                color: root.busy ? root.dim
                  : (modeSegment.armed ? root.urgent
                    : (modeSegment.active ? root.foreground : root.alpha(root.foreground, 0.62)))
                font.family: root.fontFamily
                font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.85))
                font.bold: modeSegment.active || modeSegment.armed
                textFormat: Text.PlainText
              }
            }

            MouseArea {
              id: modeMouse
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: root.requestMode(String(modeSegment.modelData.key))
              PanelToolTip {
                visible: modeMouse.containsMouse
                fontFamily: root.fontFamily
                text: modeSegment.armed
                  ? "Click again for " + root.modeName(String(modeSegment.modelData.key))
                    + " — changing mode can stop the miner or unload the model"
                  : String(modeSegment.modelData.tip)
              }
            }
          }
        }
      }
    }
  }

  MouseArea {
    id: hover
    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: Qt.NoButton
  }

  PanelToolTip {
    visible: hover.containsMouse
    fontFamily: root.fontFamily
    text: {
      if (!root.miner) return ""
      var lines = []
      var target = String(root.miner.unit || (root.miner.k8s && root.miner.k8s.deploy) || "")
      lines.push(String(root.miner.host) + " · " + target
        + (root.gpu && root.gpu.index !== undefined ? "  ·  GPU " + String(root.gpu.index) : "")
        + "  ·  port " + String(root.miner.port))
      lines.push(root.online
        ? root.miner.hashrateText + " · " + Format.formatPower(root.power) + " · " + root.temp.toFixed(0) + "°C"
        : root.stateLabel + (root.paused
            ? (root.miner.brokerHeld === true ? " (broker hold)" : " (deployment scaled to 0)")
            : ""))
      if (root.aiBusy)
        lines.push("GPU in use by AI workload"
          + (root.companionText !== "" ? ": " + root.companionText : " (miner hashrate 0)"))
      if (root.hasLlm && root.llmMode !== "")
        lines.push("mode: " + root.modeName(root.llmMode)
          + (root.llmMode === "co-mining" ? " (miner pauses while requests run, resumes after)" : ""))
      if (root.pausedBy === "" && root.miner.brokerHeld === true && root.companionText !== "")
        lines.push("co-mining: " + root.companionText)
      if (root.evictHeld)
        lines.push("eviction mode: miner paused and resident evicted (extra RAM free)")
      else if (root.pausedBy === "" && root.miner.brokerHeld === true
               && String(root.miner.brokerResident || "") !== "")
        lines.push("hold mode: miner paused, resident kept")
      if (root.pausedBy !== "") {
        var holdLine = "hold by " + root.pausedBy
        if (root.pausedReason !== "") holdLine += " · " + root.pausedReason
        if (root.pausedSince !== "") {
          var ts = Number(root.pausedSince)
          if (ts && ts > 0) {
            var ageSec = (Date.now() - ts) / 1000
            holdLine += " · held " + root.ageText(ageSec)
          }
        }
        lines.push(holdLine)
      }
      if (String(root.miner.sessionText || "") !== "")
        lines.push("user session: " + String(root.miner.sessionText))
      if (root.miner.throttled === true) {
        var windows = root.miner.srbWindows || ({})
        var sustained = Number(windows["1hr"] || windows["6hr"] || 0)
        lines.push("throttled: 1min " + Format.formatHashrate(Number(windows["1min"] || 0))
          + " vs " + Format.formatHashrate(sustained) + " sustained")
      }
      if (root.gpu) {
        var vram = root.gpu.vramTotal > 0
          ? Format.formatMiB(root.gpu.vramUsed || 0) + " / " + Format.formatMiB(root.gpu.vramTotal)
          : ""
        var used = [String(root.gpu.utilText || ""), vram, String(root.gpu.fanText || "") !== "—" ? "fan " + root.gpu.fanText : ""]
          .filter(function(part) { return part !== "" })
          .join("  ·  ")
        if (used !== "") lines.push(used)
        if (root.gpu.owner) lines.push("on card: " + String(root.gpu.owner))
      }
      if (root.companionTooltip !== "") lines.push(root.companionTooltip)
      var expected = Model.baselineText(root.miner)
      if (expected !== "" && root.online) lines.push(expected)
      if (root.gpu && root.gpu.note) lines.push(String(root.gpu.note))
      if (root.online && root.shareText !== "") lines.push(root.shareText + " accepted")
      if (root.online && root.shareText === "") lines.push("no share data for this host")
      if (root.online && root.earningsText !== "") lines.push(root.earningsText + " at the current pool rate")
      if (root.online && Number(root.miner.xmrigHashrate || 0) > 0)
        lines.push("XMR " + root.miner.xmrigText + " · " + Number(root.miner.xmrigShares || 0).toFixed(0)
          + " shares of " + Number(root.miner.xmrigSharesTotal || 0).toFixed(0)
          + (root.miner.xmrigPool ? " · " + root.miner.xmrigPool : ""))
      if (String(root.miner.software || "") !== "")
        lines.push("software: " + String(root.miner.software)
          + (root.switchable
            ? "  ·  middle-click the state to switch this slot ("
              + root.miner.softwareOptions.map(function(o) { return String(o.displayName || o.key) }).join(" / ") + ")"
            : ""))
      if (root.controllable && !root.unknown) {
        lines.push(root.stopConfirm
          ? "click again to pause — stopping a miner needs confirmation"
          : "checkbox: hold — pause miner, keep resident / resume")
        if (root.canToggleLlm)
          lines.push(root.llmLoaded
            ? "LLM button: unload " + root.llmName + " (miner keeps its own state)"
            : "LLM button: load " + root.llmName + " (miner keeps its own state)")
      }
      return lines.join("\n")
    }
  }
}
