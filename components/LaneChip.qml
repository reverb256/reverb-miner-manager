pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// One lane chip: kind tag (INF / GPU / future), lane name, true state word
// and a compact activity line. Colour is never the only cue — the state word
// carries it and the dot/tone only reinforces it. The lane object is the
// unified row from Model.laneRows, so a new lane kind renders with no view
// change beyond a kind label.
Item {
  id: root

  property var lane: null
  property bool compact: false
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property string toneKey: root.lane ? String(root.lane.tone || "muted") : "muted"
  readonly property color toneColor: root.toneKey === "accent" ? root.accent
    : (root.toneKey === "urgent" ? root.urgent : root.dim)
  readonly property bool live: root.lane ? root.lane.active === true : false
  readonly property string kindLabel: root.lane ? String(root.lane.kindLabel || "LANE") : "LANE"
  readonly property string laneName: root.lane ? String(root.lane.name || root.lane.id || "") : ""
  readonly property string stateLabel: root.lane ? String(root.lane.stateLabel || root.lane.state || "unknown") : ""
  readonly property string detailText: root.lane ? String(root.lane.detailText || "") : ""
  readonly property string tipText: root.lane ? String(root.lane.tooltip || "") : ""

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: layout.implicitHeight + (root.compact ? Style.space(8) : Style.space(10))

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(2)
    color: root.alpha(root.foreground, root.live ? 0.045 : 0.022)
    borderSpec: root.toneKey === "urgent"
      ? Border.flat(root.alpha(root.urgent, 0.28), 1)
      : Border.none()
    Behavior on color { ColorAnimation { duration: Style.duration(120) } }
  }

  Column {
    id: layout
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(8)
    anchors.rightMargin: Style.space(8)
    spacing: Style.space(2)

    Item {
      width: parent.width
      implicitHeight: Math.max(statusDot.height, kindTag.implicitHeight, laneNameText.implicitHeight)

      Rectangle {
        id: statusDot
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(5)
        height: width
        radius: width / 2
        color: root.toneColor
      }

      Text {
        id: kindTag
        anchors.left: statusDot.right
        anchors.leftMargin: Style.space(5)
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
        id: laneNameText
        anchors.left: kindTag.right
        anchors.leftMargin: Style.space(5)
        anchors.right: parent.right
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
      text: root.stateLabel
      color: root.toneColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: root.live || root.toneKey === "urgent"
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      visible: root.detailText !== ""
      width: parent.width
      text: root.detailText
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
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
