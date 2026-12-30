pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../util/format.js" as Format

// Machine drill-down under a clicked GPU row. Layer 1 (this surface) is the
// at-a-glance machine card: the four live numbers, the pause/resident summary
// and the host's inference engine as one compact row. "More detail" opens
// layer 2 in place: deeper readings, hold/companion facts and the full engine
// card with slots and history. A second row click or Close dismisses it.
Item {
  id: root

  property var miner: null
  property var gpu: null
  property var engine: null
  property var companion: null
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  property int tempWarnC: 70
  property int tempAlarmC: 80
  signal closeRequested()

  property bool deeper: false
  onVisibleChanged: if (!visible) deeper = false

  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property var facts: Model.rowFacts(root.miner, root.gpu, root.tempAlarmC)
  readonly property bool online: !!root.miner && root.miner.online === true
  readonly property bool paused: !!root.miner && root.miner.paused === true
  readonly property string title: root.miner
    ? String(root.miner.host || "") + "  ·  " + String(root.miner.label || root.miner.unit || "")
    : "GPU detail"
  readonly property string stateLabel: !root.miner ? "" : root.paused ? "paused"
    : root.online ? (root.facts.hashrate > 0 ? "mining" : "idle") : "inactive"
  readonly property color stateColor: root.online
    ? (root.facts.hashrate > 0 ? root.accent : root.dim)
    : (root.paused ? root.dim : root.urgent)

  function alpha(color, a) { return Qt.rgba(color.r, color.g, color.b, a) }
  function ageLabel(seconds) {
    var s = Math.max(0, Math.round(Number(seconds || 0)))
    if (s < 90) return s + "s ago"
    if (s < 5400) return Math.round(s / 60) + "m ago"
    return Math.round(s / 3600) + "h ago"
  }

  readonly property string tempValue: root.facts.temp > 0 && root.facts.tempReliable
    ? Format.formatTemp(root.facts.temp) : "—"
  readonly property string tempSub: {
    var m = root.miner
    var g = root.gpu
    var fan = g && g.fan !== null && g.fan !== undefined ? g.fan : (m ? m.fan : null)
    return fan !== null && fan !== undefined && Number(fan) >= 0
      ? "fan " + Math.round(Number(fan)) + "%" : ""
  }
  readonly property string powerValue: root.facts.power > 0
    ? Format.formatPower(root.facts.power) : "—"
  readonly property string vramValue: root.gpu && Number(root.gpu.vramTotal || 0) > 0
    ? Format.formatMiB(root.gpu.vramUsed || 0) : "—"
  readonly property string vramSub: root.gpu && Number(root.gpu.vramTotal || 0) > 0
    ? "of " + Format.formatMiB(root.gpu.vramTotal) : ""
  readonly property string rateValue: {
    var m = root.miner
    if (root.paused) return "paused"
    if (!root.online) return "—"
    if (m && String(m.hashrateText || "") !== "") return String(m.hashrateText)
    return root.facts.hashrate > 0 ? Format.formatHashrate(root.facts.hashrate) : "—"
  }
  readonly property string rateSub: {
    var m = root.miner
    if (!m) return ""
    var hourly = Number(m.shareRatePerHour || 0)
    if (hourly > 0) return hourly.toFixed(1) + "/h"
    var age = Number(m.lastShareAgeSec || 0)
    return age > 0 ? "share " + root.ageLabel(age) : ""
  }
  readonly property string summaryLine: {
    var m = root.miner
    var parts = []
    if (m && String(m.pausedBy || "") !== "")
      parts.push("Held by " + String(m.pausedBy)
        + (String(m.pausedReason || "") !== "" ? ": " + String(m.pausedReason) : ""))
    else if (m && m.paused === true)
      parts.push("Paused" + (String(m.pausedReason || "") !== "" ? ": " + String(m.pausedReason) : ""))
    if (root.companion)
      parts.push("Resident AI " + String(root.companion.id || root.companion.name || "workload"))
    var band = m ? Model.baselineText(m) : ""
    if (band !== "") parts.push(band)
    return parts.join("  ·  ")
  }
  readonly property color summaryColor: (root.paused
    || (!!root.miner && String(root.miner.pausedBy || "") !== "")) ? root.urgent : root.dim

  function computeDeepLines() {
    var lines = []
    var m = root.miner
    var g = root.gpu
    if (m) {
      var where = ["Unit " + String(m.unit || "—")]
      if (m.port !== undefined && m.port !== null && String(m.port) !== "")
        where.push("port " + String(m.port))
      where.push("GPU " + (g && String(g.name || "") !== "" ? String(g.name) : String(m.label || "—")))
      lines.push(where.join("  ·  "))
      if (g) {
        var util = g.util !== undefined && g.util !== null ? g.util : m.util
        var fan = g.fan !== undefined && g.fan !== null ? g.fan : m.fan
        var readings = []
        if (g.index !== undefined && g.index !== null) readings.push("card " + String(g.index))
        if (util !== undefined && util !== null) readings.push("util " + Math.round(Number(util)) + "%")
        if (fan !== undefined && fan !== null) readings.push("fan " + Math.round(Number(fan)) + "%")
        if (Number(g.vramTotal || 0) > 0)
          readings.push("VRAM " + Format.formatMiB(g.vramUsed || 0) + " / " + Format.formatMiB(g.vramTotal))
        if (readings.length > 0) lines.push(readings.join("  ·  "))
      }
      var shares = []
      if (Number(m.shareRatePerHour || 0) > 0)
        shares.push(Number(m.shareRatePerHour).toFixed(1) + " shares/h")
      if (Number(m.lastShareAgeSec || 0) > 0)
        shares.push("last share " + root.ageLabel(Number(m.lastShareAgeSec)))
      if (shares.length > 0) lines.push(shares.join("  ·  "))
    }
    if (g && String(g.note || "") !== "") lines.push(String(g.note))
    if (g && String(g.owner || "") !== "") lines.push("On card: " + String(g.owner))
    if (m && m.throttled === true) lines.push("Miner reports throttling")
    if (m && String(m.pausedBy || "") !== "") {
      lines.push("Held by " + String(m.pausedBy)
        + (String(m.pausedSince || "") !== "" ? " since " + String(m.pausedSince) : "")
        + (String(m.pausedReason || "") !== "" ? ": " + String(m.pausedReason) : ""))
    } else if (m && m.paused === true) {
      lines.push("Paused" + (String(m.pausedReason || "") !== "" ? ": " + String(m.pausedReason) : ""))
    }
    if (root.companion) {
      var c = root.companion
      lines.push("Resident AI: " + String(c.id || c.name || "workload")
        + (String(c.kind || "") !== "" ? " (" + String(c.kind) + ")" : "")
        + (String(c.state || "") !== "" ? "  ·  " + String(c.state) : ""))
    }
    return lines
  }
  readonly property var deepLines: root.computeDeepLines()

  implicitHeight: surface.implicitHeight
  width: parent ? parent.width : implicitWidth

  BorderSurface {
    id: surface
    anchors.left: parent.left
    anchors.right: parent.right
    radius: Style.cornerRadius + 3
    color: root.alpha(root.foreground, 0.032)
    borderSpec: Border.flat(root.alpha(root.accent, 0.22), 1)

    implicitHeight: detailColumn.implicitHeight + Style.space(18)

    Column {
      id: detailColumn
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      anchors.leftMargin: Style.space(11)
      anchors.rightMargin: Style.space(11)
      anchors.topMargin: Style.space(9)
      spacing: Style.space(8)

      Item {
        width: parent.width
        implicitHeight: Math.max(overline.implicitHeight, closeButton.implicitHeight)

        Text {
          id: overline
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          text: "GPU DETAIL"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          font.letterSpacing: 1.2
          topPadding: Math.ceil(Style.font.caption * 0.15)
          textFormat: Text.PlainText
        }

        Button {
          id: closeButton
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: "Close"
          bordered: false
          foreground: root.foreground
          accent: root.accent
          background: root.alpha(root.foreground, 0.055)
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          tooltipText: "Close GPU detail"
          onClicked: root.closeRequested()
        }
      }

      Item {
        width: parent.width
        implicitHeight: Math.max(titleText.implicitHeight, stateText.implicitHeight)

        Text {
          id: titleText
          anchors.left: parent.left
          anchors.right: stateText.left
          anchors.rightMargin: Style.spacing.sm
          anchors.verticalCenter: parent.verticalCenter
          text: root.title
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }

        Text {
          id: stateText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: root.stateLabel
          color: root.stateColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          textFormat: Text.PlainText
        }
      }

      Row {
        id: statRow
        width: parent.width
        spacing: 0
        readonly property real cellWidth: Math.max(0, Math.floor(width / 4))

        StatCell {
          width: statRow.cellWidth
          label: "Temp"
          value: root.tempValue
          sub: root.tempSub
          valueColor: root.facts.hot ? root.urgent : root.foreground
          foreground: root.foreground
          fontFamily: root.fontFamily
        }
        StatCell {
          width: statRow.cellWidth
          label: "Power"
          value: root.powerValue
          foreground: root.foreground
          fontFamily: root.fontFamily
        }
        StatCell {
          width: statRow.cellWidth
          label: "VRAM"
          value: root.vramValue
          sub: root.vramSub
          valueColor: root.facts.vramFull ? root.urgent : root.foreground
          foreground: root.foreground
          fontFamily: root.fontFamily
        }
        StatCell {
          width: statRow.cellWidth
          label: "Rate"
          value: root.rateValue
          sub: root.rateSub
          valueColor: root.online && root.facts.hashrate > 0 ? root.accent : root.foreground
          foreground: root.foreground
          fontFamily: root.fontFamily
        }
      }

      Text {
        visible: root.summaryLine !== ""
        width: parent.width
        text: root.summaryLine
        color: root.summaryColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Button {
        text: root.deeper ? "Show less" : "Show more detail"
        bordered: false
        foreground: root.foreground
        accent: root.accent
        background: root.alpha(root.foreground, 0.045)
        fontFamily: root.fontFamily
        fontSize: Style.font.caption
        horizontalPadding: Style.space(8)
        verticalPadding: Style.space(3)
        tooltipText: root.deeper ? "Hide extra readings" : "Show readings, holds and full engine"
        onClicked: root.deeper = !root.deeper
      }

      Column {
        visible: root.deeper && root.deepLines.length > 0
        width: parent.width
        spacing: Style.space(4)

        SectionLabel {
          width: parent.width
          text: "Readings & holds"
          foreground: root.foreground
          fontFamily: root.fontFamily
        }

        Repeater {
          model: root.deeper ? root.deepLines : []

          Text {
            required property string modelData
            width: parent ? parent.width : implicitWidth
            text: modelData
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
          }
        }
      }

      SectionLabel {
        width: parent.width
        text: "Inference engine"
        rightText: root.engine
          ? String(root.engine.name || "") + (root.engine.lane ? "  ·  " + String(root.engine.lane) : "")
          : "none for this host"
        foreground: root.foreground
        fontFamily: root.fontFamily
      }

      InferenceEngineCard {
        visible: root.engine !== null
        width: parent.width
        engine: root.engine
        compact: !root.deeper
        foreground: root.foreground
        urgent: root.urgent
        fontFamily: root.fontFamily
      }

      Text {
        visible: root.engine === null
        width: parent.width
        text: "No engine metrics entry maps to this host yet."
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
      }
    }
  }
}
