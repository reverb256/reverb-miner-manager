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
// MinerRow.qml): the same 0.05/0.02 surface, Style.spacing.lg vertical
// padding, Style.space(10) inset, the same one-word Style.space(58) state pill
// on the LEFT, bodySmall bold name and caption dim detail.
//
// The state used to be a bare bold word pinned to the right edge, so this list
// did not line up with the miner and AI rows above it: the same fleet read as
// a pill column, a chip column and a plain-text column. The pill is what makes
// it one list. A workload row differs from a miner row only in what it omits
// (no meter, no controls).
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
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property bool live: root.stateHealthy && !root.stateDimmed
  readonly property color stateColor: root.stateHealthy ? root.foreground : (root.stateDimmed ? root.dim : root.urgent)
  // A stop the user asked for is stated (dim); running-and-unhealthy or
  // unreachable is the failure, exactly as on the miner rows.
  readonly property bool stateFlagged: !root.stateHealthy && !root.stateDimmed

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: layout.implicitHeight + Style.spacing.lg * 2

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius
    color: root.alpha(root.foreground, root.live ? 0.05 : 0.02)
    borderSpec: root.stateFlagged
      ? Border.flat(root.alpha(root.urgent, 0.35), 1)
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
        radius: Style.cornerRadius
        color: root.alpha(root.foreground, root.live ? 0.08 : 0.03)
        borderSpec: root.stateFlagged
          ? Border.flat(root.alpha(root.urgent, 0.4), 1)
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
}
