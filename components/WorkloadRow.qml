pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// One model-server / media / transcode workload: state, name, where it runs,
// and a detail line (loaded model, queue depth, transcode count).
// Read-only — workload rows have no control surface by design.
//
// Geometry and colour are the panel's ONE row spec (written down in
// MinerRow.qml): the same glass row surface, Style.spacing.lg vertical
// padding, Style.space(10) inset, the same one-word status pill on the LEFT,
// bodySmall bold name and caption dim detail.
//
// The state pill uses the fleet card's tone semantics: accent for active,
// dim for paused, urgent for down. The pill is what makes the miner, AI, and
// workload lists read as one list.
Item {
  id: root

  required property string name
  property string hostText: ""
  property string stateText: ""
  property bool stateHealthy: true
  // Asleep = deliberately scaled to 0 (a k3s deployment): stated, not a
  // failure — the same vocabulary the miner rows use for a user pause.
  property bool stateDimmed: false
  property string detailText: ""
  property string tooltipText: ""
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property bool live: root.stateHealthy && !root.stateDimmed
  readonly property color stateColor: root.stateHealthy ? root.accent : (root.stateDimmed ? root.dim : root.urgent)
  // A stop the user asked for is stated (dim); running-and-unhealthy or
  // unreachable is the failure, exactly as on the miner rows.
  readonly property bool stateFlagged: !root.stateHealthy && !root.stateDimmed

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: layout.implicitHeight + Style.spacing.lg * 2

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(3)
    color: root.alpha(root.foreground, root.live ? 0.045 : 0.022)
    borderSpec: root.stateFlagged
      ? Border.flat(root.alpha(root.urgent, 0.32), 1)
      : Border.none()
  }

  Column {
    id: layout
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    spacing: Style.space(2)

    Item {
      width: parent.width
      implicitHeight: Math.max(statePill.implicitHeight, title.implicitHeight)

      BorderSurface {
        id: statePill
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        // The same fixed-width pill as the miner and AI rows, so every list in
        // the panel puts its identity text in the same column.
        implicitWidth: Style.space(58)
        implicitHeight: statePillText.implicitHeight + Style.space(4)
        radius: height / 2
        color: root.alpha(root.stateHealthy ? root.accent : (root.stateDimmed ? root.foreground : root.urgent),
          root.stateHealthy ? 0.12 : 0.08)
        borderSpec: root.stateFlagged
          ? Border.flat(root.alpha(root.urgent, 0.35), 1)
          : Border.none()

        Text {
          id: statePillText
          anchors.centerIn: parent
          width: Math.max(0, parent.width - Style.space(8))
          horizontalAlignment: Text.AlignHCenter
          elide: Text.ElideRight
          text: root.stateText
          color: root.stateColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: root.live
          textFormat: Text.PlainText
        }
      }

      Text {
        id: title
        anchors.left: statePill.right
        anchors.leftMargin: Style.spacing.md
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.name
        color: root.stateDimmed ? root.dim : root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Item {
      width: parent.width
      implicitHeight: Math.max(hostLine.implicitHeight, detail.implicitHeight)

      Text {
        id: hostLine
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: root.hostText
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: detail
        anchors.right: parent.right
        anchors.left: hostLine.right
        anchors.leftMargin: Style.spacing.md
        anchors.verticalCenter: parent.verticalCenter
        text: root.detailText
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideLeft
        textFormat: Text.PlainText
      }
    }
  }

  // Optional hover explanation (inference origin rows use this for the full
  // caller/tool/status detail; other workload rows leave it empty).
  MouseArea {
    id: hover
    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: Qt.NoButton
  }

  PanelToolTip {
    visible: hover.containsMouse && root.tooltipText !== ""
    fontFamily: root.fontFamily
    text: root.tooltipText
  }
}
