pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../util/format.js" as Format

// Inference lane tile: the desktop card's activity-first lane view. It keeps
// availability and activity as separate facts — the state word carries the
// state, the left spine shows load (in-flight seats over concurrency), and the
// seat pips break that same ratio into individual seats. A live lane gets a
// soft pulse ring; a down lane keeps the urgent border and state word, so
// colour is never the only cue. The lane object is the inference row from
// Model.laneRows.
Item {
  id: root

  property var lane: null
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property string toneKey: root.lane ? String(root.lane.tone || "muted") : "muted"
  readonly property color toneColor: root.toneKey === "accent" ? root.accent
    : (root.toneKey === "urgent" ? root.urgent : root.dim)
  readonly property bool active: root.lane ? root.lane.active === true : false
  readonly property var act: root.lane && root.lane.activity && typeof root.lane.activity === "object"
    ? root.lane.activity : ({})
  readonly property string kindLabel: root.lane ? String(root.lane.kindLabel || "LANE") : "LANE"
  readonly property string laneName: root.lane ? String(root.lane.name || root.lane.id || "") : ""
  readonly property string stateLabel: root.lane ? String(root.lane.stateLabel || root.lane.state || "unknown") : ""
  readonly property string tipText: root.lane ? String(root.lane.tooltip || "") : ""
  readonly property real load: root.lane ? Model.laneLoad(root.lane) : 0
  readonly property int seatCount: root.lane
    ? Math.max(0, Math.min(12, Number(root.lane.concurrency || 0))) : 0
  readonly property int inFlight: Math.max(0, Number(root.act.inFlight || 0))
  readonly property real tokS: Number(root.act.tokS || 0)
  readonly property real prefillTokS: Number(root.act.prefillTokS || 0)
  readonly property bool liveMotion: Style.duration(1) > 0

  readonly property string activityValue: {
    if (!root.lane) return "—"
    var state = String(root.lane.state || "")
    if (root.tokS > 0) return Format.formatRate(root.tokS) + " tok/s"
    if (root.prefillTokS > 0) return "prefill " + Format.formatRate(root.prefillTokS)
    if (state === "active") return "active"
    if (state === "idle") return "0 tok/s"
    return root.stateLabel
  }

  readonly property color activityColor: {
    if (root.tokS > 0 || root.prefillTokS > 0 || root.active) return root.accent
    if (root.toneKey === "urgent") return root.urgent
    return root.dim
  }

  readonly property string activitySub: {
    if (!root.lane) return ""
    var parts = []
    if (root.prefillTokS > 0) parts.push("prefill " + Format.formatRate(root.prefillTokS))
    var req = Number(root.act.reqPerMin || 0)
    if (isFinite(req) && req > 0) parts.push(Format.formatRate(req) + " req/min")
    var err = Number(root.act.errPerMin || 0)
    if (isFinite(err) && err > 0) parts.push(Format.formatRate(err) + " err/min")
    if (parts.length > 0) return parts.slice(0, 2).join("  ·  ")
    var detail = String(root.lane.detailText || "")
    if (detail !== "") return detail
    if (String(root.lane.state || "") === "idle") return "ready"
    if (String(root.lane.state || "") === "down") return "health check failed"
    if (root.lane.available === false) return "unavailable"
    return ""
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: layout.implicitHeight + Style.space(18)

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(2)
    color: root.alpha(root.foreground, root.active ? 0.055 : 0.022)
    borderSpec: root.toneKey === "urgent"
      ? Border.flat(root.alpha(root.urgent, 0.28), 1)
      : Border.none()
    Behavior on color { ColorAnimation { duration: Style.duration(120) } }
  }

  // Left load spine: full height is one lane; the fill is in-flight seats over
  // concurrency, so a busy inference lane reads as a filled column at a glance.
  Rectangle {
    id: spineTrack
    anchors.left: parent.left
    anchors.leftMargin: Style.space(6)
    anchors.top: parent.top
    anchors.topMargin: Style.space(8)
    anchors.bottom: parent.bottom
    anchors.bottomMargin: Style.space(8)
    width: Style.space(3)
    radius: width / 2
    color: root.alpha(root.foreground, 0.07)

    Rectangle {
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.bottom: parent.bottom
      height: root.load > 0 ? Math.max(Style.space(2), parent.height * root.load) : 0
      radius: width / 2
      color: root.toneColor
      Behavior on height { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
    }
  }

  Column {
    id: layout
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(17)
    anchors.rightMargin: Style.space(9)
    spacing: Style.space(3)

    Item {
      width: parent.width
      implicitHeight: Math.max(dotWrap.height, kindTag.implicitHeight, laneNameText.implicitHeight, stateText.implicitHeight)

      Item {
        id: dotWrap
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(7)
        height: width

        Rectangle {
          id: pulseRing
          anchors.centerIn: parent
          width: parent.width
          height: width
          radius: width / 2
          color: root.alpha(root.toneColor, 0.28)
          visible: root.active && root.liveMotion
          SequentialAnimation on scale {
            running: root.active && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.65; to: 1.7; duration: Style.duration(1400); easing.type: Easing.OutCubic }
            NumberAnimation { from: 1.7; to: 0.65; duration: Style.duration(1) }
          }
          SequentialAnimation on opacity {
            running: root.active && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.65; to: 0.0; duration: Style.duration(1400); easing.type: Easing.OutCubic }
          }
        }

        Rectangle {
          id: statusDot
          anchors.centerIn: parent
          width: Style.space(5)
          height: width
          radius: width / 2
          color: root.toneColor
          Behavior on color { ColorAnimation { duration: Style.duration(160) } }
        }
      }

      Text {
        id: kindTag
        anchors.left: dotWrap.right
        anchors.leftMargin: Style.space(4)
        anchors.verticalCenter: parent.verticalCenter
        text: root.kindLabel
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.82))
        font.bold: true
        font.letterSpacing: 1.0
        textFormat: Text.PlainText
      }

      Text {
        id: stateText
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.stateLabel
        color: root.toneColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      Text {
        id: laneNameText
        anchors.left: kindTag.right
        anchors.leftMargin: Style.space(5)
        anchors.right: stateText.left
        anchors.rightMargin: Style.space(5)
        anchors.verticalCenter: parent.verticalCenter
        text: root.laneName
        color: root.toneKey === "accent" ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Text {
      width: parent.width
      text: root.activityValue
      color: root.activityColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
      font.bold: true
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      visible: root.activitySub !== ""
      width: parent.width
      text: root.activitySub
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Item {
      id: seatsBlock
      visible: root.seatCount > 0
      width: parent.width
      implicitHeight: Math.max(seatsRow.height, seatsLabel.implicitHeight)

      Text {
        id: seatsLabel
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: Math.min(root.inFlight, root.seatCount) + "/" + root.seatCount + " seats"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.86))
        textFormat: Text.PlainText
      }

      Row {
        id: seatsRow
        anchors.left: parent.left
        anchors.right: seatsLabel.left
        anchors.rightMargin: Style.space(6)
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(3)
        readonly property real pipWidth: root.seatCount > 0
          ? Math.max(2, (width - spacing * (root.seatCount - 1)) / root.seatCount) : 0

        Repeater {
          model: root.seatCount

          Rectangle {
            required property int index

            width: seatsRow.pipWidth
            height: Style.space(4)
            radius: height / 2
            color: index < root.inFlight
              ? root.alpha(root.toneColor, 0.95)
              : root.alpha(root.foreground, 0.10)
            Behavior on color { ColorAnimation { duration: Style.duration(120) } }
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
    visible: hover.containsMouse && root.tipText !== ""
    fontFamily: root.fontFamily
    text: root.tipText
  }
}
