pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// One lane chip: kind tag (INF), lane name, true state word and a compact
// activity line. Colour is never the only cue — the state word carries it and
// the dot/tone only reinforces it. The lane object is the inference row from
// Model.laneRows.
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
  readonly property real load: root.lane ? Model.laneLoad(root.lane) : 0
  readonly property bool liveMotion: Style.duration(1) > 0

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
          visible: root.live && root.liveMotion
          SequentialAnimation on scale {
            running: root.live && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.65; to: 1.7; duration: Style.duration(1400); easing.type: Easing.OutCubic }
            NumberAnimation { from: 1.7; to: 0.65; duration: Style.duration(1) }
          }
          SequentialAnimation on opacity {
            running: root.live && root.visible && root.liveMotion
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

    // Slim activity meter: load is in-flight seats over concurrency (inference)
    // or a live mining/AI state (GPU lane). The track stays visible so an empty
    // lane reads as idle, not as a missing widget.
    Rectangle {
      width: parent.width
      height: Style.space(2)
      radius: height / 2
      color: root.alpha(root.foreground, 0.07)

      Rectangle {
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: root.load > 0 ? Math.max(height, parent.width * root.load) : 0
        radius: height / 2
        color: root.toneColor
        Behavior on width { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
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
