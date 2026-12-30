pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../util/format.js" as Format

// Lane drill-down: what a lane chip opens on click in the panel's Lanes
// section. One lane, its live counters in the same compact HUD vocabulary as
// the gateway strip, and the newest router calls routed to it (metadata
// only: model, source, status, duration — never prompt content). A second
// click on the chip or the Close button closes the card; the card sits below
// the chip grid so the grid never moves.
Item {
  id: root

  property var lane: null
  property var requests: []
  property bool requestsAvailable: false
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  signal closeRequested()

  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property bool known: root.lane !== null && root.lane !== undefined
  readonly property string toneKey: root.lane ? String(root.lane.tone || "muted") : "muted"
  readonly property color toneColor: root.toneKey === "accent" ? root.accent
    : (root.toneKey === "urgent" ? root.urgent : root.dim)
  readonly property string stateKey: root.lane ? String(root.lane.state || "unknown") : "unknown"
  readonly property bool down: root.stateKey === "down" || root.stateKey === "offline"
  readonly property var act: root.lane && root.lane.activity && typeof root.lane.activity === "object"
    ? root.lane.activity : ({})
  readonly property real tokS: root.down ? 0 : Number(root.act.tokS || 0)
  readonly property real prefillTokS: root.down ? 0 : Number(root.act.prefillTokS || 0)
  readonly property real reqPerMin: root.down ? 0 : Number(root.act.reqPerMin || 0)
  readonly property real errPerMin: root.down ? 0 : Number(root.act.errPerMin || 0)
  readonly property int inFlight: root.down ? 0 : Math.max(0, Number(root.act.inFlight || 0))
  readonly property int seatCount: root.lane ? Math.max(0, Number(root.lane.concurrency || 0)) : 0
  readonly property real load: root.known ? Model.laneLoad(root.lane) : 0
  readonly property int lastStatus: (root.act.lastStatus === null || root.act.lastStatus === undefined)
    ? -1 : Number(root.act.lastStatus)

  readonly property string metaText: {
    if (!root.known) return ""
    var bits = []
    if (String(root.lane.host || "") !== "") bits.push(String(root.lane.host))
    if (String(root.lane.tier || "") !== "") bits.push("tier " + String(root.lane.tier))
    if (String(root.lane.source || "") !== "") bits.push("via " + String(root.lane.source))
    if (root.lane.available === false) bits.push("unavailable")
    else if (root.lane.available === null || root.lane.available === undefined) bits.push("availability unknown")
    var models = Array.isArray(root.lane.models) ? root.lane.models : []
    if (models.length > 0) bits.push(models.join(", "))
    return bits.join("  ·  ")
  }
  readonly property string errorText: root.known && root.lane.raw
    ? String(root.lane.raw.error || "") : ""
  readonly property string seatsText: {
    if (!root.known || root.down) return "—"
    if (root.seatCount > 0) return Math.min(root.inFlight, root.seatCount) + "/" + root.seatCount
    return root.inFlight > 0 ? String(root.inFlight) : "—"
  }
  readonly property string loadText: {
    if (!root.known || root.down) return "—"
    if (root.seatCount > 0 || root.inFlight > 0 || root.tokS > 0) return Math.round(root.load * 100) + "%"
    return "—"
  }
  readonly property string lastStatusText: root.lastStatus >= 0 ? String(root.lastStatus) : "—"
  readonly property string callsSummary: {
    if (!root.requestsAvailable) return "unavailable"
    var n = root.requests.length
    return n + (n === 1 ? " call" : " calls")
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }
  function rateValue(value) {
    if (root.down) return "—"
    var n = Number(value || 0)
    if (!isFinite(n)) return "—"
    return Format.formatRate(n)
  }
  function two(value) {
    return value < 10 ? "0" + value : "" + value
  }
  function clock(entry) {
    var ms = Number(entry && entry.epochMs || 0)
    if (!ms) return "—"
    var d = new Date(ms)
    return two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds())
  }
  function ageText(epochMs) {
    var at = Number(epochMs || 0)
    if (at <= 0) return ""
    var age = Math.max(0, Math.round((Date.now() - at) / 1000))
    return age < 90 ? age + "s ago" : Math.round(age / 60) + "m ago"
  }
  function callTitle(entry) {
    if (!entry) return ""
    var model = String(entry.model || "")
    if (model === "") model = "unknown model"
    var who = String(entry.sourceLabel || entry.client || entry.clientIp || "")
    return who !== "" ? model + "  ·  " + who : model
  }
  function callResult(entry) {
    if (!entry) return ""
    if (entry.inProgress === true) {
      var phase = String(entry.phase || "")
      var elapsed = entry.elapsedMs
      var text = phase !== "" ? phase : "in flight"
      if (elapsed !== null && elapsed !== undefined)
        text += "  " + (Number(elapsed) / 1000).toFixed(1) + "s"
      return text
    }
    var bits = []
    if (entry.status !== null && entry.status !== undefined) bits.push(String(Number(entry.status)))
    else if (String(entry.outcome || "") !== "") bits.push(String(entry.outcome))
    var ms = entry.durationMs
    if (ms !== null && ms !== undefined) {
      var n = Number(ms)
      bits.push(n >= 1000 ? (n / 1000).toFixed(1) + "s" : Math.round(n) + "ms")
    }
    return bits.join("  ·  ")
  }
  function callFailed(entry) {
    if (!entry || entry.inProgress === true) return false
    if (Number(entry.status || 0) >= 400) return true
    var outcome = String(entry.outcome || "").toLowerCase()
    return outcome !== "" && outcome !== "ok" && outcome !== "success" && outcome !== "completed"
  }

  implicitHeight: body.implicitHeight + Style.spacing.lg * 2

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(4)
    color: root.alpha(root.foreground, 0.035)
    borderSpec: root.toneKey === "urgent"
      ? Border.flat(root.alpha(root.urgent, 0.28), 1)
      : (root.toneKey === "accent"
        ? Border.flat(root.alpha(root.accent, 0.28), 1)
        : Border.flat(root.alpha(root.foreground, 0.08), 1))
  }

  Column {
    id: body
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.topMargin: Style.spacing.lg
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    spacing: Style.space(8)

    // ---- Header: kind · name · state · Close --------------------------
    Item {
      width: parent.width
      implicitHeight: Math.max(kindTag.implicitHeight, laneName.implicitHeight,
        stateText.implicitHeight, closeButton.implicitHeight)

      BorderSurface {
        id: kindTag
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: kindLabel.implicitWidth + Style.space(10)
        height: kindLabel.implicitHeight + Style.space(4)
        radius: Style.cornerRadius
        color: root.alpha(root.toneColor, 0.14)
        borderSpec: Border.none()

        Text {
          id: kindLabel
          anchors.centerIn: parent
          text: root.known ? String(root.lane.kindLabel || "LANE") : "LANE"
          color: root.toneColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          textFormat: Text.PlainText
        }
      }

      Text {
        id: laneName
        anchors.left: kindTag.right
        anchors.leftMargin: Style.space(8)
        anchors.right: stateText.left
        anchors.rightMargin: Style.space(8)
        anchors.verticalCenter: parent.verticalCenter
        text: root.known ? String(root.lane.name || "") : ""
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: stateText
        anchors.right: closeButton.left
        anchors.rightMargin: Style.space(8)
        anchors.verticalCenter: parent.verticalCenter
        text: root.known ? String(root.lane.stateLabel || root.lane.state || "unknown") : ""
        color: root.toneColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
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
        fontSize: Style.font.bodySmall
        horizontalPadding: Style.space(9)
        verticalPadding: Style.space(4)
        tooltipText: "Close lane detail"
        onClicked: root.closeRequested()
      }
    }

    Text {
      visible: root.metaText !== ""
      width: parent.width
      text: root.metaText
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      visible: root.errorText !== ""
      width: parent.width
      text: root.errorText
      color: root.urgent
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    // ---- Counters: the gateway HUD vocabulary, one lane ----------------
    Row {
      id: statsTop
      width: parent.width
      spacing: 0
      readonly property real cellWidth: Math.max(0, Math.floor((width - 3) / 4))

      StatCell {
        width: statsTop.cellWidth
        label: "Decode"
        value: root.rateValue(root.tokS)
        sub: root.down ? "down" : "tok/s live"
        foreground: root.foreground
        valueColor: root.tokS > 0 ? root.accent : root.foreground
        fontFamily: root.fontFamily
      }

      Rectangle {
        width: 1
        height: Style.space(26)
        anchors.verticalCenter: parent.verticalCenter
        color: root.alpha(root.foreground, 0.07)
      }

      StatCell {
        width: statsTop.cellWidth
        label: "Prefill"
        value: root.rateValue(root.prefillTokS)
        sub: "tok/s prompt"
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
        width: statsTop.cellWidth
        label: "Req/min"
        value: root.rateValue(root.reqPerMin)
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
        width: statsTop.cellWidth
        label: "Err/min"
        value: root.rateValue(root.errPerMin)
        foreground: root.foreground
        valueColor: root.errPerMin > 0 ? root.urgent : root.foreground
        fontFamily: root.fontFamily
      }
    }

    Row {
      id: statsBottom
      width: parent.width
      spacing: 0
      readonly property real cellWidth: Math.max(0, Math.floor((width - 3) / 4))

      StatCell {
        width: statsBottom.cellWidth
        label: "Seats"
        value: root.seatsText
        sub: "in flight"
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
        width: statsBottom.cellWidth
        label: "Load"
        value: root.loadText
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
        width: statsBottom.cellWidth
        label: "In flight"
        value: root.down ? "—" : String(root.inFlight)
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
        width: statsBottom.cellWidth
        label: "Last status"
        value: root.lastStatusText
        sub: root.lastStatus >= 0 ? root.ageText(root.act.lastRequestAt) : ""
        foreground: root.foreground
        valueColor: root.lastStatus >= 400 ? root.urgent : root.foreground
        fontFamily: root.fontFamily
      }
    }

    // ---- Recent calls routed to this lane ------------------------------
    SectionLabel {
      width: parent.width
      text: "Recent calls"
      rightText: root.callsSummary
      foreground: root.foreground
      fontFamily: root.fontFamily
    }

    Text {
      visible: root.requests.length === 0
      width: parent.width
      text: root.requestsAvailable
        ? "No recent calls routed to this lane"
        : "Router request log unavailable"
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      textFormat: Text.PlainText
    }

    Column {
      id: callsColumn
      visible: root.requests.length > 0
      width: parent.width
      spacing: Style.space(3)

      Repeater {
        model: root.requests

        Item {
          required property var modelData

          width: callsColumn.width
          implicitHeight: Math.max(callTime.implicitHeight, callTitle.implicitHeight, callResult.implicitHeight)

          Text {
            id: callTime
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: root.clock(modelData)
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            textFormat: Text.PlainText
          }

          Text {
            id: callTitle
            anchors.left: callTime.right
            anchors.leftMargin: Style.space(8)
            anchors.right: callResult.left
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            text: root.callTitle(modelData)
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }

          Text {
            id: callResult
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.callResult(modelData)
            color: root.callFailed(modelData) ? root.urgent
              : (modelData.inProgress === true ? root.accent : root.dim)
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            textFormat: Text.PlainText
          }
        }
      }
    }
  }
}
